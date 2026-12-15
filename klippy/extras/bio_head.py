# One bioprinter head: [bio_head <name>]. See bio_heads.py.
#
# Copyright (C) 2026 Nicholas Karr <nick@karrmedia.com>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
from . import bio_heads


def load_config_prefix(config):
    return bio_heads.load_config_prefix(config)
