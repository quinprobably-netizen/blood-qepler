import unittest

import attributes


class DeviceAttributes(unittest.TestCase):
    def test_extract_only_unique_integer_constants(self):
        source = "priv const A: i32 = 55\npub const B: i32 = 4 // a count\n"
        self.assertEqual(attributes.read_numbers(source, ("A","B")), {"A":55,"B":4})
        for bad in ("", "// "+source, source+source, source.replace("i32","u32"),
                    source.replace("55","55 + 1"), source.replace("55","-1")):
            self.assertRaises(ValueError, attributes.read_numbers, bad, ("A","B"))

    def test_generated_header_uses_the_candidate_value(self):
        text = attributes.probe({"PCI_BUS_ID": 44})
        self.assertIn("CU_DEVICE_ATTRIBUTE_PCI_BUS_ID == 44", text)
        self.assertNotIn("CU_DEVICE_ATTRIBUTE_PCI_BUS_ID == 33", text)
        self.assertIn("cuDeviceGetAttribute", text)
        self.assertIn("cuLaunchKernel", text)


if __name__ == "__main__":
    unittest.main()
