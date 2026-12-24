#!/usr/bin/env python3
"""Package an i.MX Nest logical NAND image for unfr0zen restore."""
import argparse
import hashlib
from pathlib import Path
import struct
from image_report import validate_components, begin_image, finish_image

ROOT = Path(__file__).resolve().parents[1]
NAND_SIZE = 0x20000000
BLOCK_SIZE = 0x20000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uboot", type=Path,
                        default=None)
    parser.add_argument("--images", type=Path, default=None)
    parser.add_argument("--output", type=Path,
                        default=None)
    parser.add_argument('--board', choices=['diamond3', 'onyx'], default='diamond3')
    args = parser.parse_args()
    if args.images is None:
        args.images = ROOT / ('output/onyx/images' if args.board == 'onyx' else 'output/images')
    if args.uboot is None:
        name = 'u-boot-sdp-5.8d44-onyx-0NUR' if args.board == 'onyx' else 'u-boot-sdp-5.2d43'
        args.uboot = args.images / (name + '-nand.bin')
    if args.output is None:
        args.output = args.images / (args.board + '-buildroot.bin')
    boot = args.uboot.read_bytes()
    if len(boot) < 0x420 or boot[0x400:0x404] != bytes.fromhex("d1002040"):
        parser.error("U-Boot must contain an i.MX IVT at offset 0x400")
    boot_data, own, csf = struct.unpack_from("<III", boot, 0x410)
    data_offset = 0x400 + boot_data - own
    if data_offset < 0 or data_offset + 12 > len(boot):
        parser.error("U-Boot boot-data pointer is outside the image")
    boot_start, boot_size = struct.unpack_from("<II", boot, data_offset)
    if boot_size > len(boot) or len(boot) > 0x180000:
        parser.error("U-Boot image must contain its boot-data span and fit the NAND reservation")
    if csf:
        csf_off = csf - boot_start
        if 0 <= csf_off + 4 <= len(boot) and boot[csf_off] == 0xD4:
            csf_len = struct.unpack_from(">H", boot, csf_off + 1)[0]
            pos = csf_off + 4
            end = min(len(boot), csf_off + csf_len)
            auth_blocks = []
            while pos + 4 <= end:
                ctag, clen = boot[pos], struct.unpack_from(">H", boot, pos + 1)[0]
                if clen < 4 or pos + clen > end:
                    break
                if ctag == 0xCA:
                    bpos = pos + 12
                    while bpos + 8 <= pos + clen:
                        auth_blocks.append(struct.unpack_from(">II", boot, bpos))
                        bpos += 8
                pos += clen
            ocram_blocks = [(a, l) for a, l in auth_blocks if 0x00900000 <= a < 0x00920000]
            if ocram_blocks:
                ocram_spans = ", ".join(f"0x{a:08x}+0x{l:x}" for a, l in ocram_blocks)
                print(f"  WARNING: {args.uboot.name} HAB CSF authenticates OCRAM ({ocram_spans}) "
                      "(SDP-signed; will fail HAB on cold NAND boot of HAB-closed hardware)")
            elif auth_blocks:
                spans = ", ".join(f"0x{a:08x}+0x{l:x}" for a, l in auth_blocks)
                print(f"  HAB CSF: NAND-bootable ({spans})")
    boot_partition = bytearray(b"\xff" * 0x400000)
    # Recovery preserves or regenerates the FCB using the target chip's geometry.
    # The ROM's DBBT search area still needs valid empty-table records.
    dbbt = struct.pack("<5I", 0, 0x54424244, 0x01000000, 0, 0).ljust(2048, b"\x00")
    for offset in range(0x80000, 0x100000, BLOCK_SIZE):
        boot_partition[offset:offset + len(dbbt)] = dbbt
    for offset in [0x100000, 0x280000]:
        boot_partition[offset:offset + len(boot)] = boot
    ubi = (args.images / "rootfs.ubi").read_bytes()
    if not ubi.startswith(b"UBI#") or len(ubi) % BLOCK_SIZE:
        parser.error("rootfs.ubi must be an erase-block-aligned UBI image")
    ubi_limit = 0x1F400000 if args.board == "diamond3" else NAND_SIZE - 0x400000 - 4 * BLOCK_SIZE
    if len(ubi) > ubi_limit:
        parser.error("UBI image overlaps the oopsdata/bad-block-table reservation")
    components = [
        ("u-boot-1", 0x100000, len(boot), 0x180000),
        ("u-boot-2", 0x280000, len(boot), 0x180000),
        ("ubi", 0x400000, len(ubi), ubi_limit),
    ]
    validate_components(components)
    print("  DBBT: four generated records in 0x00080000–0x000fffff")
    payloads = [('fit', 'kernel_fdt.itb'), ('kernel', 'zImage'), ('dtb', 'imx6ul-onyx.dtb')] \
        if args.board == 'onyx' else [('kernel', 'uImage'), ('dtb', 'imx6sx-diamond3.dtb'),
                                     ('initramfs', 'uInitrd')]
    for name, filename in payloads + [('rootfs', 'rootfs.ubifs')]:
        payload = args.images / filename
        if payload.exists():
            print(f"  {name}: {payload.stat().st_size} bytes [dynamic UBI volume mapping]")
    begin_image(components)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("wb") as image:
        for _ in range(NAND_SIZE // 1048576):
            image.write(b"\xff" * 1048576)
        for offset, contents in [(0, boot_partition), (0x400000, ubi)]:
            image.seek(offset)
            image.write(contents)
    sha = hashlib.sha256()
    with args.output.open("rb") as image:
        for chunk in iter(lambda: image.read(1048576), b""):
            sha.update(chunk)
    digest = sha.hexdigest()
    checksum = args.output.with_suffix(args.output.suffix + ".sha256")
    checksum.write_text(f"{digest}  {args.output.name}\n")
    finish_image(args.output, NAND_SIZE)
    print(f"  SHA-256: {digest}")


if __name__ == "__main__":
    main()
