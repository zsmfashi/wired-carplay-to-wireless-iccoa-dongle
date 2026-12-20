# SPDX-License-Identifier: 0BSD
import unittest

from connection import ssh_args


class Connection(unittest.TestCase):
    def test_explicit_verified_alias(self):
        command = ssh_args("lab@carlink-test")
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("ForwardAgent=no", command)
        self.assertEqual(command[-1], "lab@carlink-test")
        self.assertNotIn("-i", command)

    def test_no_embedded_options(self):
        for bad in ["", "-v", "user@-x", "host name", "host\n", "user@host:123", "host;echo"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ssh_args(bad)
