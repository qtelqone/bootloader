import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "unlock_q1_bootloader.py"
PATCH_PATH = REPO_ROOT / "seccfg_mtkclient.patch"

UNPATCHED_SECCFG = """class SecCfgV3:
    def __init__(self, _hwc, mtk, custom_sej_hw=None, loglevel=20):
        self.hwtype = None
        self.data = None
        self.org_data = None
        self.hwc = _hwc
        self.mtk = mtk
        self.info_header = b"AND_SECCFG_v\\x00\\x00\\x00\\x00"
        self.magic = 0x4D4D4D4D
        self.seccfg_ver = 3
        self.seccfg_size = 0x1860
        self.seccfg_enc_len = 0x01000000  # 0x07F20000 for unlocked
        self.seccfg_enc_offset = 0
        self.endflag = 0x45454545
        self.sw_sec_lock_try = 0
        self.sw_sec_lock_done = 0
        self.page_size = 0
        self.page_count = 0
        self.imginfo = b"\\x00" * (0x68 * 20)
"""

UNPATCHED_DALEGACY = """class DaLegacy:
    def finish(self, value):
        self.usbwrite(self.Cmd.FINISH_CMD)  # D9
        ack = self.usbread(1)[0]
        if ack is self.Rsp.ACK:
            self.usbwrite(pack(">I", value))
            ack = self.usbread(1)[0]
            if ack is self.Rsp.ACK:
                return True
        return False
"""

UNPATCHED_DAHANDLER = """class DaHandler:
    def handle(self, subcmd, args):
            if subcmd == "noop":
                pass
            elif subcmd == "poke":
                addr = getint(args.address)
                filename = args.filename
                data = args.data
                self.da_poke(addr=addr, data=data, filename=filename)
"""


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
    )


class TestUnlockCli(unittest.TestCase):
    def test_help_root_and_all_subcommands(self):
        subcommands = [
            [],
            ["patch"],
            ["inspect-lk"],
            ["backup"],
            ["unlock"],
            ["relock-factory"],
            ["wdt-reboot"],
        ]
        for sub in subcommands:
            with self.subTest(subcommand=" ".join(sub) or "<root>"):
                res = run_cli(*sub, "--help")
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                self.assertIn("usage:", res.stdout.lower())

    def test_patch_file_is_valid_unified_diff(self):
        self.assertTrue(PATCH_PATH.is_file(), "seccfg_mtkclient.patch is missing")
        lines = PATCH_PATH.read_text(encoding="utf-8").splitlines()
        hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

        files = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("--- "):
                self.assertLess(i + 1, len(lines), "missing +++ header after ---")
                self.assertTrue(lines[i + 1].startswith("+++ "), f"expected +++ header at line {i + 2}")
                files.append((line[4:].split("\t")[0], lines[i + 1][4:].split("\t")[0]))
                i += 2
                hunk_count = 0
                while i < len(lines) and not lines[i].startswith("--- "):
                    m = hunk_re.match(lines[i])
                    self.assertIsNotNone(m, f"expected @@ hunk header at line {i + 1}: {lines[i]!r}")
                    old_expected = int(m.group(2)) if m.group(2) is not None else 1
                    new_expected = int(m.group(4)) if m.group(4) is not None else 1
                    old_seen = 0
                    new_seen = 0
                    i += 1
                    while i < len(lines) and not lines[i].startswith(("@@ ", "--- ")):
                        hline = lines[i]
                        if hline.startswith(" "):
                            old_seen += 1
                            new_seen += 1
                        elif hline.startswith("-"):
                            old_seen += 1
                        elif hline.startswith("+"):
                            new_seen += 1
                        elif hline.startswith("\\ No newline"):
                            pass
                        else:
                            self.fail(f"invalid unified diff line at {i + 1}: {hline!r}")
                        i += 1
                    self.assertEqual(old_seen, old_expected, "hunk old line count mismatch")
                    self.assertEqual(new_seen, new_expected, "hunk new line count mismatch")
                    hunk_count += 1
                self.assertGreater(hunk_count, 0, "file diff contained no hunks")
            else:
                self.fail(f"unexpected line outside file diff at {i + 1}: {line!r}")

        patched_targets = [dst for _, dst in files]
        self.assertEqual(len(patched_targets), 3)
        self.assertTrue(any("seccfg.py" in t for t in patched_targets))
        self.assertTrue(any("dalegacy_lib.py" in t for t in patched_targets))
        self.assertTrue(any("mtk_da_handler.py" in t for t in patched_targets))

    def test_patch_seccfg_py_and_idempotency(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            seccfg_file = Path(tmpdir) / "seccfg.py"
            seccfg_file.write_text(UNPATCHED_SECCFG, encoding="utf-8")

            first = run_cli("patch", "--seccfg-py", str(seccfg_file))
            self.assertEqual(first.returncode, 0, msg=first.stderr)
            self.assertIn("Patched seccfg.py", first.stdout)

            patched = seccfg_file.read_text(encoding="utf-8")
            self.assertIn('os.environ.get("SECCFG_HWTYPE", "V2")', patched)
            self.assertIn('[b"\\x00" * 0x68 for _ in range(20)]', patched)

            second = run_cli("patch", "--seccfg-py", str(seccfg_file))
            self.assertEqual(second.returncode, 0, msg=second.stderr)
            self.assertIn("already patched", second.stdout)

    def test_patch_full_synthetic_venv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            venv = Path(tmpdir) / "venv"
            pkg = venv / "lib" / "python3.11" / "site-packages" / "mtkclient" / "Library"
            seccfg = pkg / "Hardware" / "seccfg.py"
            dalegacy = pkg / "DA" / "legacy" / "dalegacy_lib.py"
            dahandler = pkg / "DA" / "mtk_da_handler.py"

            for path, content in [
                (seccfg, UNPATCHED_SECCFG),
                (dalegacy, UNPATCHED_DALEGACY),
                (dahandler, UNPATCHED_DAHANDLER),
            ]:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

            res = run_cli("patch", "--mtk-venv", str(venv))
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("Patched seccfg.py", res.stdout)
            self.assertIn("Patched dalegacy_lib.py", res.stdout)
            self.assertIn("Patched mtk_da_handler.py", res.stdout)

            self.assertIn("if ack == self.Rsp.ACK:", dalegacy.read_text(encoding="utf-8"))
            self.assertIn('getattr(args, "filename", None)', dahandler.read_text(encoding="utf-8"))

            res2 = run_cli("patch", "--mtk-venv", str(venv))
            self.assertEqual(res2.returncode, 0, msg=res2.stderr)
            self.assertEqual(res2.stdout.count("already patched"), 3)

    def test_inspect_lk_synthetic_images(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            modulus = bytes((i * 7 + 3) % 256 for i in range(256))
            pubkey = b"\x00" * 8 + modulus + b"\x11" * 260

            # Build synthetic lk_a.bin with MTK header, markers, and embedded RSA modulus.
            header = b"\x88\x16\x88\x58" + struct.pack("<I", 0x1000) + b"lk" + b"\x00" * 30
            body = (
                b"\x00" * 64
                + b"AND_SECCFG_v\x00"
                + b"\x00" * 16
                + b"sec_fb_unlock.c\x00"
                + b"Yes (Volume UP)"
                + b"\x00" * 32
                + modulus
                + b"\x00" * 32
            )
            lk_data = header + body
            lk_path = Path(tmpdir) / "lk_a.bin"
            lk_path.write_bytes(lk_data)

            # Build synthetic vbmeta_a.bin matching the AVB 2.0 header fields unpacked by inspect-lk.
            auth_sz = 64
            pk_off = 16
            pk_sz = len(pubkey)
            vb_hdr = struct.pack(
                ">4sIIQQIQQQQQQ",
                b"AVB0",
                1,
                0,
                auth_sz,
                pk_off + pk_sz,
                0,
                0,
                0,
                0,
                0,
                pk_off,
                pk_sz,
            )
            vb_data = vb_hdr + b"\x00" * (256 - len(vb_hdr)) + b"\x00" * auth_sz + b"\x00" * pk_off + pubkey
            vb_path = Path(tmpdir) / "vbmeta_a.bin"
            vb_path.write_bytes(vb_data)

            res = run_cli("inspect-lk", "--lk", str(lk_path), "--vbmeta", str(vb_path))
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("name=lk", res.stdout)
            self.assertIn(hex(lk_data.find(b"AND_SECCFG_v")), res.stdout)
            self.assertIn(hex(lk_data.find(b"sec_fb_unlock.c")), res.stdout)
            self.assertIn(hex(lk_data.find(b"Yes (Volume UP)")), res.stdout)
            self.assertIn(hashlib.sha256(pubkey).hexdigest(), res.stdout)
            self.assertIn(hex(lk_data.find(modulus)), res.stdout)


if __name__ == "__main__":
    unittest.main()
