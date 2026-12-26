# -*- coding: utf-8 -*-
"""zstd で圧縮したファイル（.zst）の読み書き。open_bin(path) は、元のファイルが無くて path.zst だけある時も同じように読める。
作るのは jra_pack.py から。要るもの: pip install zstandard（Python 3.14 以降は不要。.zst を使わない時も不要）
"""
import hashlib
import io
import os
import sys

BLOCK = 1 << 20


def _lib():
    """(圧縮, 戻す, 書き出し口, 読み出し口)。.zst を使う時に初めて読み込む"""
    try:
        from compression import zstd as z                    # Python 3.14 以降
        P = z.CompressionParameter
        return (lambda b, level=12: z.compress(b, level), z.decompress,
                lambda f, level: z.ZstdFile(f, "wb", options={P.compression_level: level, P.window_log: 27, P.enable_long_distance_matching: 1, P.checksum_flag: 1}),
                lambda f: z.ZstdFile(f, "rb", options={z.DecompressionParameter.window_log_max: 27}))
    except ImportError:
        pass
    try:
        import zstandard as z
    except ImportError:
        sys.exit("zstandard が無い: pip install zstandard")
    return (lambda b, level=12: z.ZstdCompressor(level=level).compress(b), lambda b: z.ZstdDecompressor().decompress(b),
            lambda f, level: z.ZstdCompressor(compression_params=z.ZstdCompressionParameters.from_level(
                level, window_log=27, enable_ldm=True, write_checksum=True)).stream_writer(f, closefd=False),
            lambda f: z.ZstdDecompressor(max_window_size=1 << 27).stream_reader(f, read_across_frames=True))


def exists(path):
    return os.path.exists(path) or os.path.exists(path + ".zst")


def open_bin(path):
    """open(path, "rb") の代わり。元があれば元を、無ければ .zst を読む。途中で切れた .zst は例外になる"""
    if os.path.exists(path) or not os.path.exists(path + ".zst"):
        return open(path, "rb")
    return io.BufferedReader(Whole(path + ".zst"), BLOCK)


class Whole(io.RawIOBase):
    """.zst を頭から読む。最後まで読めたかを、別に書いてある元の大きさ（末尾の印）で確かめる"""
    def __init__(self, path):
        self.f = open(path, "rb")
        self.f.seek(-16, 2)
        t = self.f.read(16)
        if t[:4] != b"\x50\x2a\x4d\x18" or int.from_bytes(t[4:8], "little") != 8:
            self.f.close()
            raise ValueError(f"壊れている（末尾の印が無い）: {path}")
        self.size, self.n, self.path = int.from_bytes(t[8:], "little"), 0, path
        self.f.seek(0)
        self.r = _lib()[3](self.f)

    def readable(self):
        return True

    def readinto(self, b):
        d = self.r.read(len(b))
        b[:len(d)] = d
        self.n += len(d)
        if not d and len(b) and self.n != self.size:
            raise ValueError(f"壊れている（{self.n:,} / {self.size:,} バイトしか読めない）: {self.path}")
        return len(d)

    def close(self):
        if not self.closed:
            self.f.close()
        super().close()


def sha(f):
    h = hashlib.sha256()
    while b := f.read(BLOCK):
        h.update(b)
    return h.hexdigest()


def pack_zst(path, level=12):
    tmp = path + ".zst.tmp"
    n = 0
    with open(path, "rb") as i, open(tmp, "wb") as o:
        w = _lib()[2](o, level)
        while b := i.read(BLOCK):
            w.write(b)
            n += len(b)
        w.close()
        # 読み飛ばしてよい印（zstd の決まりにある skippable frame）として、元の大きさを付ける。zstd コマンドでもそのまま戻せる
        o.write(b"\x50\x2a\x4d\x18" + (8).to_bytes(4, "little") + n.to_bytes(8, "little"))
    with open(path, "rb") as a, io.BufferedReader(Whole(tmp), BLOCK) as b:
        if sha(a) != sha(b):
            sys.exit(f"戻すと元と違う: {path}")
    os.replace(tmp, path + ".zst")
