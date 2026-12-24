
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from bio_errata_check import (
    scan_linked_code,
    check_linked_binary,
)


def w(value):
    return value.to_bytes(4, "little")


class BioErrataTests(unittest.TestCase):

    def test_real_jal_bug2(self):
        self.assertEqual(
            scan_linked_code(w(0xD54FF0EF), 4),
            [(0, 0xD54FF0EF, "BUG2 phantom-rs2")],
        )

    def test_safe_jals(self):
        image = w(0xD3EFF0EF) + w(0xD2AFF0EF)
        self.assertEqual(scan_linked_code(image, 8), [])

    def test_mixed_instruction_lengths(self):
        image = b"\x01\x00" + w(0xD54FF0EF)
        self.assertEqual(
            scan_linked_code(image, 6),
            [(2, 0xD54FF0EF, "BUG2 phantom-rs2")],
        )

    def test_bug1(self):
        self.assertEqual(
            scan_linked_code(w(0x00080037), 4),
            [(0, 0x00080037, "BUG1 phantom-rs1")],
        )

    def test_i_type_bug2(self):
        self.assertEqual(
            scan_linked_code(w(0x01400513), 4),
            [(0, 0x01400513, "BUG2 phantom-rs2")],
        )

    def test_rsb_are_not_bug2(self):
        image = b"".join(map(
            w, [0x01400033, 0x01400023, 0x01400063]
        ))
        self.assertEqual(scan_linked_code(image, 12), [])

    def test_utype_field_20(self):
        # lui x10, 0xa0 and auipc x10, 0xa0: bits [19:15] are 20.
        for word in (0x000A0537, 0x000A0517):
            with self.subTest(word=hex(word)):
                self.assertEqual(
                    scan_linked_code(w(word), 4),
                    [(0, word, "phantom-rs1-quantum")],
                )

    def test_utype_field_30(self):
        # lui x11, 0xff0 is what a constant 0x00FF0000 compiles to.
        for word in (0x00FF05B7, 0x00FF0597):
            with self.subTest(word=hex(word)):
                self.assertEqual(
                    scan_linked_code(w(word), 4),
                    [(0, word, "phantom-rs1-event")],
                )

    def test_utype_other_fields_unchanged(self):
        # Fields 21 and 29 have no effect; field 16 stays BUG1 only.
        image = w(0x000A8537) + w(0x000E8537)
        self.assertEqual(scan_linked_code(image, 8), [])
        self.assertEqual(
            scan_linked_code(w(0x00080037), 4),
            [(0, 0x00080037, "BUG1 phantom-rs1")],
        )

    def test_jal_field_30_not_reported(self):
        # JAL is outside this rule: bits [19:15] are part of its offset.
        word = 0x000F00EF
        self.assertEqual(scan_linked_code(w(word), 4), [])

    def test_appended_data_excluded(self):
        image = b"\x01\x00\x00\x00" + w(0xD54FF0EF)
        self.assertEqual(scan_linked_code(image, 2), [])

    def test_invalid_extents(self):
        for end in (0, 3, 6):
            with self.subTest(end=end):
                with self.assertRaises(ValueError):
                    scan_linked_code(w(0xD54FF0EF), end)

    def test_truncated_instruction(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            scan_linked_code(b"\xef\xf0", 2)

    def test_long_instruction(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            scan_linked_code(b"\x1f\x00", 2)

    def test_invalid_footer(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "image.bin"

            binary.write_bytes(b"\x01\x00")
            with self.assertRaisesRegex(ValueError, "footer"):
                check_linked_binary(binary)

            binary.write_bytes(b"\x01\x00" + w(3))
            with self.assertRaisesRegex(
                ValueError, "Invalid executable extent"
            ):
                check_linked_binary(binary)

    def test_integration_of_binary_footer(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "image.bin"
            source_image = b"\x01\x00" + w(0xD54FF0EF)

            # The dangerous word is data, outside the executable extent.
            binary.write_bytes(source_image + w(2))
            self.assertEqual(check_linked_binary(binary), 2)
            self.assertEqual(binary.read_bytes(), source_image)

            # The same word is executable and must be rejected.
            binary.write_bytes(source_image + w(6))
            with self.assertRaisesRegex(ValueError, "BUG2"):
                check_linked_binary(binary)

    def test_errata_policy_error_removes_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "image.bin"
            binary.write_bytes(w(0xD54FF0EF) + w(4))

            with self.assertRaisesRegex(ValueError, "Unsafe"):
                check_linked_binary(binary, on_errata="error")

            self.assertFalse(binary.exists())

    def test_errata_policy_warn_keeps_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "image.bin"
            binary.write_bytes(w(0xD54FF0EF) + w(4))

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                code_end = check_linked_binary(binary, on_errata="warn")

            self.assertEqual(code_end, 4)
            self.assertTrue(binary.exists())
            warning = stdout.getvalue() + stderr.getvalue()
            self.assertIn("WARNING", warning)
            self.assertIn("BUG2", warning)

    def test_errata_policy_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "image.bin"
            binary.write_bytes(w(0xD54FF0EF) + w(4))

            with self.assertRaises(ValueError):
                check_linked_binary(binary, on_errata="bogus")


if __name__ == "__main__":
    unittest.main()