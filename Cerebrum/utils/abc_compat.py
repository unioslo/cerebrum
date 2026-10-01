# -*- coding: utf-8 -*-
#
# Copyright 2018-2026 University of Oslo, Norway
#
# This file is part of Cerebrum.
#
# Cerebrum is free software; you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# Cerebrum is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Cerebrum; if not, write to the Free Software Foundation,
# Inc., 59 Temple Place, Suite 330, Boston, MA 02111-1307, USA.
""" collections mapping for py2 and py3 """

from __future__ import (
    absolute_import,
)

import sys

if sys.version_info >= (3, 3):
    # PY3: collections.abc is introduced in 3.3,
    #      and collections.Mapping disappears in 3.8.
    #      The six.moves.collection_abc import is broken in some versions, so
    #      better to avoid it.
    from collections.abc import Mapping, Iterable, Sequence, Sized, Callable
else:
    from collections import Mapping, Iterable, Sequence, Sized, Callable
