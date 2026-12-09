#!/usr/bin/env python3
#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#
# Drop the labels that hold another controller's unit addresses from a
# restored ifupdown config, as the restore runs on controller-0. Only labels
# (<iface>:<id>) are removed; a base interface holding one of the addresses
# is reported and left in place. A dropped label can carry the default
# gateway, so the gateways of the dropped labels are reported with the base
# interface they were on.
#
# Usage: drop_peer_unit_labels.py <interfaces_dir> <address> [...]
# Prints JSON: {"dropped": [<label>, ...],
#               "gateways": [{"device": <base>, "gateway": <address>}, ...]}

import ipaddress
import json
import os
import re
import shutil
import sys

ADDRESS_RE = re.compile(r'^\s*address\s+(\S+)', re.MULTILINE)
GATEWAY_RE = re.compile(r'^\s*gateway\s+(\S+)', re.MULTILINE)


def normalize(address):
    """Return the canonical form of an address, ignoring any prefix."""
    try:
        return str(ipaddress.ip_address(address.split('/')[0]))
    except ValueError:
        return None


def read_file(path):
    with open(path) as handle:
        return handle.read()


def file_addresses(text):
    return {normalize(a) for a in ADDRESS_RE.findall(text)}


def update_auto(interfaces_dir, dropped):
    path = os.path.join(interfaces_dir, 'auto')
    if not dropped or not os.path.isfile(path):
        return
    with open(path) as handle:
        lines = handle.read().splitlines()
    staged = path + '.new'
    with open(staged, 'w') as handle:
        for line in lines:
            if line.startswith('auto '):
                line = ' '.join(w for w in line.split() if w not in dropped)
            handle.write(line + '\n')
    shutil.copymode(path, staged)
    os.replace(staged, path)


def drop_labels(interfaces_dir, addresses):
    wanted = {normalize(a) for a in addresses} - {None}
    dropped = []
    gateways = []
    if not wanted:
        return dropped, gateways
    for name in sorted(os.listdir(interfaces_dir)):
        if not name.startswith('ifcfg-'):
            continue
        iface = name[len('ifcfg-'):]
        path = os.path.join(interfaces_dir, name)
        text = read_file(path)
        if not wanted.intersection(file_addresses(text)):
            continue
        if ':' not in iface:
            sys.stderr.write("WARNING: base interface %s holds another "
                             "controller's unit address; left in place\n" % iface)
            continue
        for gateway in GATEWAY_RE.findall(text):
            if normalize(gateway):
                gateways.append({'device': iface.split(':')[0],
                                 'gateway': normalize(gateway)})
        os.remove(path)
        dropped.append(iface)
    update_auto(interfaces_dir, dropped)
    return dropped, gateways


def main():
    if len(sys.argv) < 2 or not os.path.isdir(sys.argv[1]):
        sys.stderr.write("usage: %s <interfaces_dir> <address> [...]\n"
                         % sys.argv[0])
        return 1
    dropped, gateways = drop_labels(sys.argv[1], sys.argv[2:])
    print(json.dumps({'dropped': dropped, 'gateways': gateways}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
