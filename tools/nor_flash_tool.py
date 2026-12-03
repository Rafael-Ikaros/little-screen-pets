"""Read or provision the GD32E230 board's SPI1 NOR through a RAM-only service."""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zlib


RAM = 0x20000000
RAM_SIZE = 0x2000
CODE_SIZE = 0x1000
MAILBOX = RAM + 0x1000
BUFFER = RAM + 0x1100
BUFFER_SIZE = 0xB00
MAGIC = 0x31524F4E
CAP_PROGRAM_CHUNK = 1
CAP_SECTOR_CRC32 = 2
CAPACITY = 0x1000000
SECTOR = 4096
JEDEC_ID = 0xC84018
INFO, READ, ERASE_SECTOR, PROGRAM_PAGE, PROGRAM_CHUNK, SECTOR_CRC32 = range(1, 7)
ERRORS = {
    1: "SPI timed out",
    2: "invalid address, size or alignment",
    3: "command outside the write window",
    4: "NOR stayed busy",
    5: "NOR write-enable state did not change as expected",
    6: "expected the running firmware's 72 MHz clock configuration",
    7: "unknown mailbox command",
}


class ToolError(Exception):
    pass


def build_service(output):
    sources = Path(__file__).resolve().parent
    programs = {}
    for name in ("clang", "ld.lld", "llvm-objcopy"):
        path = shutil.which(name)
        if path is None:
            raise ToolError(f"{name} was not found on PATH; add the LLVM bin directory")
        programs[name] = path
    with tempfile.TemporaryDirectory(prefix="gd32-nor-") as temp:
        work = Path(temp)
        obj, elf, binary = (work / f"service.{ext}" for ext in ("o", "elf", "bin"))
        subprocess.run([
            programs["clang"], "--target=arm-none-eabi", "-mcpu=cortex-m23", "-mthumb", "-O2",
            "-std=c11", "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
            "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-ffunction-sections",
            "-fdata-sections", "-Wall", "-Wextra", "-Werror", "-c",
            str(sources / "nor_flash_ram.c"), "-o", str(obj),
        ], check=True)
        subprocess.run([
            programs["ld.lld"], "--gc-sections", "--no-undefined", "-T",
            str(sources / "nor_flash_ram.ld"), str(obj), "-o", str(elf),
        ], check=True)
        subprocess.run([programs["llvm-objcopy"], "-O", "binary", str(elf), str(binary)], check=True)
        image = binary.read_bytes()
    if not 0 < len(image) <= CODE_SIZE:
        raise ToolError("linked RAM service exceeds its 4 KiB code region")
    output.write_bytes(image)
    return {"service": str(output), "bytes": len(image)}


def poll_until(check, description):
    deadline = time.monotonic() + 5.0
    while not check():
        if time.monotonic() >= deadline:
            raise ToolError(f"timed out waiting for {description}")
        time.sleep(0.001)


class NorService:
    def __init__(self, target, capabilities):
        self.target = target
        self.capabilities = capabilities
        self.request = 0

    def command(self, opcode, address=0, length=0):
        self.request += 1
        self.target.write_memory_block32(MAILBOX + 12, [opcode, address, length])
        self.target.write32(MAILBOX + 4, self.request)
        self.target.flush()
        def completed():
            return self.target.read32(MAILBOX + 8) == self.request

        description = f"NOR command {opcode} at 0x{address:06X}"
        try:
            poll_until(completed, description)
        except KeyboardInterrupt:
            if opcode in (ERASE_SECTOR, PROGRAM_PAGE, PROGRAM_CHUNK):
                poll_until(completed, description)
            raise
        result, value = self.target.read_memory_block32(MAILBOX + 24, 2)
        if result:
            failed_address = value if opcode == PROGRAM_CHUNK else address
            raise ToolError(f"NOR command {opcode} at 0x{failed_address:06X}: {ERRORS.get(result, result)}")
        return value

    def info(self):
        jedec = self.command(INFO)
        status = self.target.read_memory_block8(BUFFER, 3)
        return {"jedec": f"{jedec:06X}", "status": [f"{byte:02X}" for byte in status],
                "capacity": CAPACITY if jedec == JEDEC_ID else None, "spi_hz_nominal": 4_500_000}

    def chunks(self, address, length):
        for offset in range(0, length, BUFFER_SIZE):
            size = min(BUFFER_SIZE, length - offset)
            self.command(READ, address + offset, size)
            data = bytes(self.target.read_memory_block8(BUFFER, size))
            if len(data) != size:
                raise ToolError(f"short SWD read at 0x{address + offset:06X}")
            yield data

    def program_chunk(self, address, data):
        if not 0 < len(data) <= BUFFER_SIZE:
            raise ToolError(f"program chunk must contain 1 to {BUFFER_SIZE} bytes")
        self.target.write_memory_block8(BUFFER, data)
        self.command(PROGRAM_CHUNK, address, len(data))


@contextmanager
def connect(args, image, write_start=0, write_length=0):
    from pyocd.core.helpers import ConnectHelper
    from pyocd.core.session import Session
    from pyocd.core.target import Target

    probes = ConnectHelper.get_all_connected_probes(blocking=False, unique_id=args.uid)
    if len(probes) != 1:
        raise ToolError(f"expected one debug probe, found {len(probes)}; use --uid if several are connected")
    options = {
        "target_override": "cortex_m", "frequency": args.frequency, "dap_protocol": "swd",
        "cmsis_dap.limit_packets": args.limit_packets,
        "connect_mode": "attach", "reset_type": "system", "resume_on_disconnect": False,
        "auto_unlock": False, "no_config": True, "cache.enable_memory": False,
    }
    with Session(probes[0], options=options) as session:
        target = session.board.target
        if ((target.read32(0xE000ED00) >> 4) & 0xFFF) != 0xD20:
            raise ToolError("selected probe is not connected to a Cortex-M23")
        was_running = target.get_state() in (Target.State.RUNNING, Target.State.SLEEPING)
        saved_ram = None
        try:
            target.halt()
            poll_until(lambda: target.get_state() == Target.State.HALTED, "core halt")
            if target.read_core_register_raw("xpsr") & 0x1FF:
                raise ToolError("core halted in an exception handler; retry with the application running")
            cfg = target.read32(0x40021004)
            if (cfg & 0x883D07FC) != 0x08040008:
                raise ToolError(f"RCU_CFG0=0x{cfg:08X}; start the 72 MHz GD32E230 firmware first")
            saved_ram = bytes(target.read_memory_block8(RAM, RAM_SIZE))
            target.write_memory_block8(RAM, image)
            if bytes(target.read_memory_block8(RAM, len(image))) != image:
                raise ToolError("RAM service upload readback mismatch")
            target.write_memory_block32(MAILBOX, [0] * 8 + [write_start, write_length])
            target.write_core_register_raw("control", 0)
            target.write_core_register_raw("primask", 1)
            target.write_core_registers_raw(["msp", "lr", "xpsr", "pc"],
                                            [RAM + RAM_SIZE, 0xFFFFFFFF, 1 << 24, RAM])
            target.flush()
            target.resume()
            poll_until(lambda: target.read32(MAILBOX) == MAGIC, "RAM service startup")
            result, capabilities = target.read_memory_block32(MAILBOX + 24, 2)
            if result:
                raise ToolError(f"RAM service startup: {ERRORS.get(result, result)}")
            yield NorService(target, capabilities)
        finally:
            if saved_ram is None:
                if was_running:
                    target.resume()
            else:
                try:
                    target.halt()
                    poll_until(lambda: target.get_state() == Target.State.HALTED, "RAM service halt")
                    target.write_memory_block8(RAM, saved_ram)
                    target.flush()
                finally:
                    # Peripheral state changed, so return via the internal-flash reset vector.
                    target.set_vector_catch(0)
                    target.reset()
                    if target.get_state() == Target.State.HALTED:
                        target.resume()


def check_range(address, length):
    if address < 0 or length <= 0 or address + length > CAPACITY:
        raise ToolError("range must fit within the 16 MiB NOR address space")


def sha_path(path):
    return path.with_name(path.name + ".sha256")


def backup_metadata_path(path):
    return path.with_name(path.name + ".json")


def load_backup(path, write_start, write_length):
    metadata_path = backup_metadata_path(path)
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        address, length, sha = metadata["address"], metadata["length"], metadata["sha256"]
    except FileNotFoundError:
        # Older backups recorded only the digest and always covered the full NOR.
        address, length = 0, CAPACITY
        fields = sha_path(path).read_text(encoding="utf-8").split()
        sha = fields[0] if fields else ""
    except (ValueError, KeyError, TypeError) as exc:
        raise ToolError(f"invalid backup metadata: {metadata_path}") from exc
    if type(address) is not int or type(length) is not int or not isinstance(sha, str):
        raise ToolError(f"invalid backup metadata: {metadata_path}")
    check_range(address, length)
    offset = write_start - address
    if offset < 0 or offset + write_length > length:
        raise ToolError("backup must cover the complete write sector range")
    data = path.read_bytes()
    if len(data) != length:
        raise ToolError("backup file size does not match its recorded length")
    if hashlib.sha256(data).hexdigest() != sha.lower():
        raise ToolError("backup SHA-256 does not match")
    return data[offset:offset + write_length]


def save_read(service, output, address, length, backup, verify=False):
    partial = output.with_name(output.name + ".partial")
    digest = hashlib.sha256()
    written = 0
    report_at = 1024 * 1024
    with partial.open("xb") as stream:
        for block in service.chunks(address, length):
            stream.write(block)
            digest.update(block)
            written += len(block)
            if backup and written >= report_at:
                print(f"Backed up {written / (1024 * 1024):.1f} / {length / (1024 * 1024):.1f} MiB",
                      file=sys.stderr)
                report_at += 1024 * 1024
    if written != length:
        raise ToolError(f"short read; kept {partial}")
    sha = digest.hexdigest()
    with partial.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ToolError(f"file SHA-256 mismatch; kept {partial}")
    if verify:
        print("Verifying backup against a second read of the same NOR range", file=sys.stderr)
        digest = hashlib.sha256()
        for block in service.chunks(address, length):
            digest.update(block)
        if digest.hexdigest() != sha:
            raise ToolError(f"second NOR read differs; kept {partial}")
    if output.exists():
        raise ToolError(f"output already exists; kept {partial}")
    partial.rename(output)
    if backup:
        with backup_metadata_path(output).open("x", encoding="utf-8") as stream:
            json.dump({"address": address, "length": length, "sha256": sha}, stream)
            stream.write("\n")
    return {"output": str(output), "address": address, "bytes": written, "sha256": sha}


def write_resource(service, address, payload, original, verify='bytes'):
    if not service.capabilities & CAP_PROGRAM_CHUNK:
        raise ToolError("RAM image lacks chunk programming; run build and select the new image before writing")
    if verify == 'crc32' and not service.capabilities & CAP_SECTOR_CRC32:
        raise ToolError('RAM image lacks sector CRC32 verification; build and select the new service')
    if original is None:
        wanted = payload
        pending = range(0, len(payload), SECTOR)
        tail_offset = len(payload) % SECTOR
        if tail_offset:
            last_sector = b"".join(service.chunks(address + pending[-1], SECTOR))
            if len(last_sector) != SECTOR:
                raise ToolError("short read of the last NOR sector; no erase issued")
            wanted += last_sector[tail_offset:]
    else:
        # Validate the entire affected region before the first erase.
        wanted = payload + original[len(payload):]
        current = b"".join(service.chunks(address, len(original)))
        if len(current) != len(original):
            raise ToolError("short NOR preflight read; no erase issued")
        pending = []
        for offset in range(0, len(original), SECTOR):
            end = offset + SECTOR
            actual = current[offset:end]
            if actual == wanted[offset:end]:
                continue
            if actual != original[offset:end]:
                raise ToolError(f"NOR no longer matches the backup at sector 0x{address + offset:06X}; no erase issued")
            pending.append(offset)

    total_bytes = len(pending) * SECTOR
    report_step = 256 * 1024
    report_at = report_step
    started = time.monotonic()
    for verified, offset in enumerate(pending, start=1):
        start = address + offset
        sector = wanted[offset:offset + SECTOR]
        service.command(ERASE_SECTOR, start, SECTOR)
        for chunk_offset in range(0, SECTOR, BUFFER_SIZE):
            chunk = sector[chunk_offset:chunk_offset + BUFFER_SIZE]
            if chunk != b"\xff" * len(chunk):
                service.program_chunk(start + chunk_offset, chunk)
        if verify == 'crc32':
            actual = service.command(SECTOR_CRC32, start, SECTOR)
            expected = zlib.crc32(sector)
            if actual != expected:
                raise ToolError(f'NOR sector CRC32 mismatch at 0x{start:06X}: {actual:08X} != {expected:08X}')
        elif b"".join(service.chunks(start, SECTOR)) != sector:
            raise ToolError(f"NOR readback mismatch at sector 0x{start:06X}")
        verified_bytes = verified * SECTOR
        if verified_bytes >= report_at or verified_bytes == total_bytes:
            print(f"Programmed and verified {verified} / {len(pending)} sectors "
                  f"({time.monotonic() - started:.1f}s; {verify})", file=sys.stderr, flush=True)
            report_at += report_step
    return {"address": address, "bytes": len(payload), "erased_sectors": len(pending),
            "sha256": hashlib.sha256(payload).hexdigest(), "verified": True,
            "verification": verify}


def execute(args):
    if args.command == "build":
        return build_service(args.output)
    if args.service is None:
        raise ToolError("pass --service PATH before the command (build produces the RAM binary)")
    image = args.service.read_bytes()
    if not 0 < len(image) <= CODE_SIZE:
        raise ToolError("invalid RAM service image size")
    if args.frequency <= 0:
        raise ToolError("--frequency must be positive")

    write_start = write_length = 0
    if args.command in ("backup", "read"):
        address, length = args.address, args.length
        check_range(address, length)
        paths = [args.output, args.output.with_name(args.output.name + ".partial")]
        if args.command == "backup":
            paths.extend((backup_metadata_path(args.output), sha_path(args.output)))
        for path in paths:
            if path.exists():
                raise ToolError(f"output already exists: {path}")
    elif args.command == "write":
        if not args.confirm_write:
            raise ToolError("write requires --confirm-write")
        if args.address % SECTOR:
            raise ToolError("write address must be aligned to a 4 KiB sector")
        payload = args.input.read_bytes()
        check_range(args.address, len(payload))
        write_start = args.address
        write_length = (len(payload) + SECTOR - 1) // SECTOR * SECTOR
        check_range(write_start, write_length)
        if write_length == CAPACITY:
            raise ToolError("whole-chip writes are disabled")
        original = None if args.no_backup else load_backup(args.backup, write_start, write_length)

    from pyocd.core import exceptions

    try:
        with connect(args, image, write_start, write_length) as service:
            info = service.info()
            if args.command == "info":
                return info
            if info["capacity"] != CAPACITY:
                raise ToolError(f"expected JEDEC C84018; read {info['jedec']}")
            if args.command == "write":
                return write_resource(service, write_start, payload, original, args.verify)
            return save_read(service, args.output, address, length, args.command == "backup",
                             getattr(args, "verify", False))
    except exceptions.Error as exc:
        raise ToolError(f"pyOCD: {exc}") from exc


def integer(value):
    return int(value, 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", type=Path, help="RAM service binary built with the build command")
    parser.add_argument("--uid", help="debug probe serial number or a unique substring")
    parser.add_argument("--frequency", type=integer, default=1_000_000, help="SWD frequency in Hz (default 1000000)")
    parser.add_argument("--limit-packets", action=argparse.BooleanOptionalAction, default=True,
                        help="limit CMSIS-DAP to one in-flight packet (default: enabled)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("info", help="read JEDEC ID and three status bytes")
    build = commands.add_parser("build", help="build the RAM service using clang, ld.lld and llvm-objcopy")
    build.add_argument("output", type=Path)
    backup = commands.add_parser("backup", help="save a NOR range and its SHA-256 metadata")
    backup.add_argument("output", type=Path)
    backup.add_argument("--address", type=integer, default=0, help="start address (default: 0)")
    backup.add_argument("--length", type=integer, default=CAPACITY, help="length in bytes (default: 16 MiB)")
    backup.add_argument("--verify", action="store_true", help="compare with a second read of the same range")
    read = commands.add_parser("read", help="read a byte range into a file")
    read.add_argument("output", type=Path)
    read.add_argument("--address", type=integer, required=True)
    read.add_argument("--length", type=integer, required=True)
    write = commands.add_parser("write", help="write a resource and verify every changed sector")
    write.add_argument("input", type=Path)
    write.add_argument("--address", type=integer, required=True, help="start address aligned to 4 KiB")
    backup_choice = write.add_mutually_exclusive_group(required=True)
    backup_choice.add_argument("--backup", type=Path, help="verified backup covering every affected sector")
    backup_choice.add_argument("--no-backup", action="store_true", help="write without a backup or full preflight read")
    write.add_argument("--confirm-write", action="store_true", help="authorize erase/program of affected sectors")
    write.add_argument('--verify', choices=('bytes', 'crc32'), default='bytes',
                       help='verify every sector by host byte comparison (default) or full-sector on-device CRC32')
    args = parser.parse_args()
    try:
        print(json.dumps(execute(args)))
    except ModuleNotFoundError as exc:
        if exc.name != "pyocd":
            raise
        print("pyOCD is required for device commands. Use the Python environment with pyOCD installed.", file=sys.stderr)
        return 1
    except (ToolError, OSError, subprocess.CalledProcessError) as exc:
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
