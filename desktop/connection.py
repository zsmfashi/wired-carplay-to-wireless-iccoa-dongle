# SPDX-License-Identifier: 0BSD
"""All connection details belong in the user's OpenSSH configuration."""

import re


def ssh_args(host):
    if not re.fullmatch(r"(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*", host, flags=re.ASCII):
        raise ValueError("Use an OpenSSH host alias, hostname, or user@host")
    return [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
        host,
    ]
