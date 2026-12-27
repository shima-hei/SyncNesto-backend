"""画像検証のテストで使う壊れた画像。"""

import struct
import zlib


def png_without_image_data() -> bytes:
    """寸法は正しいが、画像データ（IDAT）を持たないPNGを返す。"""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + checksum

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")
