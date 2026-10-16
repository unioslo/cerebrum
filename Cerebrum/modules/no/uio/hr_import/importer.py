# -*- coding: utf-8 -*-
#
# Copyright 2020-2026 University of Oslo, Norway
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
"""
UIO import

This import mixin adds:

- Aff -> account-type change sync (for simple cases)
- Manager groups sync (adm-leder-<location>)
- Reservation group sync (reservation from online publication)
"""
from __future__ import (
    absolute_import,
    division,
    print_function,
    unicode_literals,
)
import contextlib
import logging

from Cerebrum.modules.hr_import.employee_import import EmployeeImportBase

from .leader_groups import ManagerGroupSync
from .reservation_group import ReservationGroupUpdater
from .account_type import AccountTypeUpdater

logger = logging.getLogger(__name__)


def _get_affiliations(db_object, account_types):
    return set(
        (r['affiliation'], r['status'], r['ou_id'])
        for r in db_object.list_affiliations(
            person_id=db_object.entity_id,
            affiliation=account_types.restrict_affiliation,
            source_system=account_types.restrict_source))


@contextlib.contextmanager
def auto_account_type(person, account_type_updater):
    """
    Automatically update account types from changes in context.

    Usage:
    ::

        account_type_updater = AccountTypeUpdater(...)
        with auto_account_type(person, account_type_updater):
            # update affiliations on <person>
            person.add_affiliation(...)

    """
    before = _get_affiliations(person, account_type_updater)

    # start context: process person affiliations
    yield

    # update account types from contextual changes
    after = _get_affiliations(person, account_type_updater)
    added = after - before
    removed = before - after
    logger.debug("account type update: person-id=%d, added=%s, removed=%s",
                 person.entity_id, repr(added), repr(removed))
    if added or removed:
        account_type_updater.sync(person, added=added, removed=removed)


class AccountTypeMixin(EmployeeImportBase):
    """
    Account Type (account affiliation) mixin.

    Import mixin that tries to update account types on affiliation change.
    """
    def __init__(self, *args, **kwargs):
        super(AccountTypeMixin, self).__init__(*args, **kwargs)
        # Account type updater
        self._account_update = AccountTypeUpdater(
            self.db,
            restrict_affiliation=self.const.affiliation_ansatt,
            restrict_source=self.source_system)

    def update(self, hr_object, db_object):
        with auto_account_type(db_object, self._account_update):
            super(AccountTypeMixin, self).update(hr_object, db_object)

    def remove(self, hr_object, db_object):
        with auto_account_type(db_object, self._account_update):
            super(AccountTypeMixin, self).remove(hr_object, db_object)


class ManagerGroupMixin(EmployeeImportBase):
    """
    Manager group mixin.

    Import mixin that update manager groups according to the
    ``hr_object.leader_ous`` attribute.
    """
    def __init__(self, *args, **kwargs):
        super(ManagerGroupMixin, self).__init__(*args, **kwargs)
        self._mgr_groups = ManagerGroupSync(self.db)

    def update(self, hr_object, db_object):
        super(ManagerGroupMixin, self).update(hr_object, db_object)
        manager_ous = tuple(hr_object.leader_ous)
        logger.debug("ManagerGroupMixin: entity-id=%d manager at ou=%s",
                     db_object.entity_id, repr(manager_ous))
        ou_objects = tuple(self._get_ou(ou_lookup)
                           for ou_lookup in manager_ous)
        self._mgr_groups.sync(db_object.entity_id, ou_objects)

    def remove(self, hr_object, db_object):
        super(ManagerGroupMixin, self).remove(hr_object, db_object)
        logger.debug("ManagerGroupMixin: removing entity-id=%d",
                     db_object.entity_id)
        self._mgr_groups.sync(db_object.entity_id, set())


class ReservationGroupMixin(EmployeeImportBase):
    """
    Reservation group mixin.

    Import mixin that updates membership in a *reservation group* according to
    the ``hr_object.reserved`` attribute.
    """
    def __init__(self, *args, **kwargs):
        super(ReservationGroupMixin, self).__init__(*args, **kwargs)
        self._reservation_group = ReservationGroupUpdater(self.db)

    def update(self, hr_object, db_object):
        super(ReservationGroupMixin, self).update(hr_object, db_object)
        is_reserved = hr_object.reserved
        logger.debug("ReservationGroupMixin: entity-id=%d is-reserved=%s",
                     db_object.entity_id, repr(is_reserved))
        self._reservation_group.set(db_object.entity_id, is_reserved)

    def remove(self, hr_object, db_object):
        super(ReservationGroupMixin, self).remove(hr_object, db_object)
        logger.debug("ReservationGroupMixin: removing entity-id=%d",
                     db_object.entity_id)
        self._reservation_group.set(db_object.entity_id, False)


class UioEmployeeImportMixin(AccountTypeMixin, ManagerGroupMixin,
                             ReservationGroupMixin, EmployeeImportBase):
    """
    Custom UiO employee import with mixins for:

     - Automatically adding or removing "account type" (account affiliations)
     - Adding/removing employees from manager groups (adm-leder-<org-unit>)
     - Adding/removing employees from reservation group

    """
    pass
