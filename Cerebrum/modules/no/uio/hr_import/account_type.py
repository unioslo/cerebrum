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
Update *account types* (acccunt affiliations) from person affiliation changes.

The intention is to keep account types of a primary account in sync with any
person affiliations changes.  We only sync these affiliations if:

 1. The person only owns *one* account

 2. That account is/was only used for *a similar purpose*.  E.g. we *only*
    update employee account types if the account is *only* used as an employee
    account (i.e. has account types of a given affiliation from a given source
    system).

In all other cases, any attempt to automatically assign account type will
likely end up doing the wrong thing.

TODO
-----
There are probaly some more improvements to do here.  Some thoughts:

Account selection
    We could probably handle multiple accounts better.  Maybe update the
    primary account for users with more than one account?  Or look for and
    update the highest weighted account with account types from the hr-import
    source, for accounts with multiple sources?

Multiple sources
    We could probably update account types for accounts with account types from
    other sources.  Note that we should *only* add new account types if the
    account already have account types from the hr-import source, however.

Better handling of external changes
    We should probably consider all person affiliations from the hr-import
    source, not only the ones that have been added/removed in the current
    transaction?  This means we could retroactively apply changes in future
    updates if we change the rules or fix bugs,  but would work poorly for
    removals (as we don't really have enough source info on these).
"""
from __future__ import (
    absolute_import,
    division,
    print_function,
    unicode_literals,
)
import contextlib
import logging

from Cerebrum.Utils import Factory

logger = logging.getLogger(__name__)


def _get_account_by_id(db, account_id):
    ac = Factory.get('Account')(db)
    ac.find(account_id)
    return ac


class _UpdateError(RuntimeError):
    pass


class AccountTypeUpdater(object):
    """
    Account type updater.

    ::

        ansatt = PersonAffiliation('ANSATT')
        sap = AuthoritativeSystem('SAP')
        ac_type_update = AccountTypeUpdater(db, ansatt, sap)

        ac_type_update(person,
                       added=[(ansatt, 3)]
                       removed=[(ansatt, 4), (ansatt, 5)])

    """

    def __init__(self, database, restrict_affiliation, restrict_source):
        """
        :param database:

        :param PersonAffiliation restrict_affiliation:
            Restrict account_types to this affiliation.  We will not touch an
            account if any of the account_types are of another affiliation
            type.

        :param AuthoritativeSystem restrict_source:
            Restrict account_types to affiliations backed by this source
            system.  We will not touch an account if any of the account_types
            are currently maintained from other source systems.
        """
        self.db = database
        self.restrict_affiliation = restrict_affiliation
        self.restrict_source = restrict_source

    def _get_account(self, person):
        """ Find the appropriate account to target. """
        accounts = person.get_accounts()
        if len(accounts) != 1:
            raise _UpdateError("found %d accounts" % (len(accounts),))
        return _get_account_by_id(self.db, accounts[0]['account_id'])

    def _verify_account_types(self, account):
        """
        Verify existing account_types for an owner/account.
        """
        account_id = account.entity_id
        account_types = account.get_account_types()

        # Verify that the account doesn't have any incompatible account_types
        for row in account_types:
            if row['affiliation'] != int(self.restrict_affiliation):
                raise _UpdateError(
                    'account_id=%r has affiliation(s) besides %r' %
                    (account_id, self.restrict_affiliation))

        # Verify that all account_types that *are* backed by a *real*
        # affiliation is from the given source_system.
        pe = Factory.get('Person')(self.db)
        for row in account_types:
            hits = pe.list_affiliations(
                person_id=row['person_id'],
                ou_id=row['ou_id'],
                affiliation=row['affiliation'],
            )
            if len(hits) < 1:
                # The owner doesn't have this affiliation - we don't really
                # care about the source system if the affiliation is obsolete.
                continue
            if any(hit['source_system'] != int(self.restrict_source)
                   for hit in hits):
                raise _UpdateError(
                    'account_id=%r has affiliation(s) from source(s) '
                    'besides %r' % (account_id, self.restrict_source))

    def _clear_account_type(self, account, affiliation, ou_id):
        # Verify that the account will remain with at least *one* account type
        account_types = set((r['affiliation'], r['ou_id'])
                            for r in account.get_account_types())
        if len(account_types) <= 1:
            raise _UpdateError(
                "won't delete last account type for account-id=%d"
                % (account.entity_id,)
            )
        if (affiliation, ou_id) not in account_types:
            raise _UpdateError(
                'account-id=%d has no account-type %s@%s'
                % (account.entity_id, affiliation, ou_id)
            )
        account.del_account_type(ou_id, affiliation)
        logger.info("Removed account type %s@%s to account-id=%d",
                    affiliation, ou_id, account.entity_id)

    def _set_account_type(self, account, affiliation, ou_id):
        account_types = set((r['affiliation'], r['ou_id'])
                            for r in account.get_account_types())
        if (affiliation, ou_id) in account_types:
            raise _UpdateError(
                'account_id=%d already has type %s@%s',
                account.entity_id, affiliation, ou_id)
        account.set_account_type(ou_id, affiliation)
        logger.info("Added account type %s@%s to account-id=%d",
                    affiliation, ou_id, account.entity_id)

    def sync(self, person, to_add, to_remove):
        try:
            account = self._get_account(person)
        except _UpdateError as e:
            logger.info("No appropriate account for person-id=%d: %s",
                        person.entity_id, e)
            return

        try:
            self._verify_account_types(account)
        except _UpdateError as e:
            logger.info("Incompatible account types for person-id=%d: %s",
                        person.entity_id, e)
            return

        for affiliation, ou_id in to_add:
            try:
                self._set_account_type(account, affiliation, ou_id)
            except _UpdateError as e:
                logger.info(
                    "Could not set account type for person-id=%d: %s",
                    person.entity_id, e)

        for affiliation, ou_id in to_remove:
            try:
                self._clear_account_type(account, affiliation, ou_id)
            except _UpdateError as e:
                logger.info(
                    "Could not clear account type for person-id=%d: %s",
                    person.entity_id, e)


def _get_affiliations(db_object, account_types):
    return set(
        (r['affiliation'], r['ou_id'])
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
    logger.debug("account type update: person-id=%d, add=%s, remove=%s",
                 person.entity_id, repr(added), repr(removed))
    if added or removed:
        account_type_updater.sync(person, to_add=added, to_remove=removed)
