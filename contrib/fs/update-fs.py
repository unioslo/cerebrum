#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright 2003-2026 University of Oslo, Norway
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
Update FS persons with Cerebrum data.

Cerebrum is typically the authoritative source for usernames and email
addresses.  This script writes these attributes back to FS for primary accounts
known in Cerebrum.


Process
--------
The script lists attributes in FS for *all* known persons (current and previous
students, with or without affiliations).  If a matching person exists in
Cerebrum, their username and/or email address is updated in FS.


History
--------
This is a re-implementation of ``contrib/no/update_FS_mailadr.py``.  The
behaviour is similar, but this update adds better handling of update conflicts,
and support for alternative keys for matching persons.


Future improvements
--------------------
Better matching
    Move away from using the Norwegian national ID (fnr, NO_BIRTHNO) as
    identifier between Cerebrum and FS.  A better candidate is the FS person
    identifier (NO_FSNO, personlopenr).

Email address
    Standardize on basic *uid* addresses rather than primary email address,
    i.e. prefer *uid@institution*.  These addresses are more stable.

"""
from __future__ import (
    absolute_import,
    division,
    print_function,
    unicode_literals,
)
import argparse
import logging

import cereconf

import Cerebrum.logutils
import Cerebrum.logutils.options
from Cerebrum import database
from Cerebrum.Utils import Factory
from Cerebrum.modules.no.access_FS import FS
from Cerebrum.utils import argutils
from Cerebrum.utils import reprutils

logger = logging.getLogger(__name__)


class AttrCache(reprutils.ReprFieldMixin):
    """
    Cached proxy for a key-value store with unique values.

    Wraps a *source* cache and a callback to update the source on changes.
    Empty values are treated as *no value* (i.e. removal).

    The callback ``set_value(key, value)`` is called by :meth:`.set` to perform
    updates.  The cache is only updated if the callback succeeds.

    Example:
    ::

        source = {'foo': 1, 'bar': 2}

        def set_value(key, value):
            if value:
                source[key] = value
            else:
                source.pop(key)

        cache = AttrCache("example", dict(source), set_value)
        cache.set('foo', None)  # remove foo
        cache.set('bar', 3)     # update bar
        cache.set('baz', 1)     # add baz

    """

    repr_module = False
    repr_id = False
    repr_fields = ("name",)

    def __init__(self, name, cache, set_value):
        """
        :param str name: Cache name (for debugging and logging).
        :param dict cache: Initial cached values from the source.
        :param callable set_value: Callback for updating the source.
        """
        self.name = name
        self.set_value = set_value

        self._cache = cache
        # Reverse cache to enforce uniqueness
        self._rev_cache = {v: k for k, v in self._cache.items()
                           if v is not None}

    def get(self, key):
        """ Get the current cached value for *key*. """
        return self._cache.get(key)

    def set(self, key, new_value):
        """
        Update *key* to *new_value* and update the cache.

        :rtype: bool
        :returns: True if the value was set, False on conflict or error.
        """
        old_value = self._cache.get(key)
        new_value = new_value or None
        logger.debug("%s - setting key=%r: %r -> %r",
                     self.name, key, old_value, new_value)

        if old_value == new_value:
            logger.debug("%s - no change for key=%r value=%r",
                         self.name, key, new_value)
            return True

        if new_value and new_value in self._rev_cache:
            # Conflict - value already exists for another key
            logger.debug("%s - conflict for key=%r value=%r",
                         self.name, key, new_value)
            return False

        try:
            self.set_value(key, new_value)
        except Exception:
            logger.warning("%s - error for key=%r value=%r",
                           self.name, key, new_value, exc_info=True)
            return False

        if old_value and old_value in self._rev_cache:
            del self._rev_cache[old_value]

        self._cache[key] = new_value
        if new_value:
            self._rev_cache[new_value] = key

        if not old_value:
            logger.info("%s - added key=%r: %r",
                        self.name, key, new_value)
        elif not new_value:
            logger.info("%s - removed key=%r: %r",
                        self.name, key, old_value)
        else:
            logger.info("%s - updated key=%r: %r -> %r",
                        self.name, key, old_value, new_value)
        return True


class AttributeSync(reprutils.ReprFieldMixin):
    """ Abstract attribute syncer for unique FS attributes. """

    repr_module = False
    repr_id = False
    repr_fields = ("dryrun",)

    name = "abstract-sync"

    max_rounds = 2
    """
    Number of update rounds to attempt.

    Multiple rounds handle cascading changes caused by uniqueness constraints.
    E.g. if Person 1 changes from A to B, and Person 2 changes from B to C,
    processing Person 1 first would fail.  By skipping conflicts in round 1,
    Person 2's update succeeds, allowing Person 1 to complete in round 2.

    Update chains longer than *max_rounds* will fail, and cyclic updates always
    fail.  Any failed updates are logged as ERRORs.
    """
    # A smarter person with more time could probably implement an algorithm that
    # can do this in one pass (would probably involve resolving the changes into
    # a DAG, and breaking cycles by temporarily removing a value).

    def __init__(self, db, fs_db, dryrun=True):
        """
        :type db: Cerebrum.database.Database
        :type fs_db: Cerebrum.modules.no.access_FS.FS
        :type dryrun: bool
        """
        self._db = db
        self._fs_db = fs_db
        self.dryrun = dryrun

    def list_crb_values(self):
        """
        Generate key-value pairs from Cerebrum.

        These are the authoritative values that *should* exist in FS.

        :returns: Iterable of (fs-key, fs-value) pairs.
        """
        raise NotImplementedError("Abstract sync - no Cerebrum cache")

    def list_fs_values(self):
        """
        Generate key-value pairs from FS.

        Should return the current state for *all* persons in FS, including
        those without the attribute set.

        :returns: Iterable of (fs-key, fs-value) pairs.
        """
        raise NotImplementedError("Abstract sync - no FS lister")

    def update_fs_value(self, key, value):
        """
        Update a key-value pair in FS.

        :raises: Exception if the update fails.
        """
        raise NotImplementedError("Abstract sync - no FS update")

    def finalize(self):
        # No explicit rollback - keeps transaction and cache in sync during
        # the run (avoids uniqueness conflicts in dryrun mode).
        #
        # TODO: Wouldn't it be better to do everyting in one big transaction
        # in commit-mode as well??
        if not self.dryrun:
            self._fs_db.commit()

    def __call__(self, ignore_keys=None, ignore_values=None):

        ignore_keys = set(ignore_keys or ())
        ignore_values = set(ignore_values or ())

        # Callback for cache updates
        def _set_value(key, value):
            self.update_fs_value(key, value)
            self.finalize()

        logger.debug("%s - caching cerebrum values...", self.name)
        crb_cache = dict(self.list_crb_values())
        logger.info("%s - found %d authoritative values",
                    self.name, len(crb_cache))

        logger.debug("%s - caching fs state...", self.name)
        _fs_cache = dict(self.list_fs_values())
        all_keys = set(_fs_cache)
        fs_cache = AttrCache(self.name, _fs_cache, _set_value)
        logger.info("%s - found state for %d entries in fs",
                    self.name, len(all_keys))

        # Update queues - these contain *keys* that needs an update

        to_add = set()
        to_update = set()
        to_remove = set()

        for key in sorted(all_keys):
            # ignores - don't touch these keys and values
            if key in ignore_keys:
                logger.info("%s - Ignoring key: %r", self.name, key)
                continue
            old_value = fs_cache.get(key)
            if old_value in ignore_values:
                logger.info("%s - Ignoring old value: %r",
                            self.name, old_value)
                continue
            new_value = crb_cache.get(key)
            if new_value in ignore_values:
                logger.info("%s - Ignoring new value: %r",
                            self.name, new_value)
                continue

            if old_value and not new_value:
                to_remove.add(key)
            elif new_value and not old_value:
                to_add.add(key)
            elif old_value != new_value:
                to_update.add(key)

        to_set = to_add | to_update
        logger.info("%s - found %d changes (add=%d, update=%d, remove=%d)",
                    self.name, len(to_set) + len(to_remove),
                    len(to_add), len(to_update), len(to_remove))

        # Process removals first - they won't cause conflicts and may prevent them.
        for key in sorted(to_remove):
            if fs_cache.set(key, None):
                to_remove.discard(key)

        # Log any failed removals (shouldn't happen).
        for key in sorted(to_remove):
            logger.error("%r - failed removing %r: %r",
                         self, key, fs_cache.get(key))

        # Process additions/updates in multiple rounds to handle cascading changes.
        #
        # Potential improvement - we could keep processing the `to_set` queue
        # until it's empty, or until a given pass no longer removes any of the
        # entries.
        round_no = 0
        while round_no < self.max_rounds and to_set:
            round_no += 1

            for key in sorted(to_set):
                new_value = crb_cache.get(key)
                if fs_cache.set(key, new_value):
                    to_set.discard(key)

        for key in sorted(to_set):
            logger.error("%r - failed updating %r: %r -> %r",
                         self, key, fs_cache.get(key), crb_cache.get(key))


class UsernameSync(AttributeSync):
    """ Sync usernames to FS. """

    name = "username"

    def list_crb_values(self):
        person = Factory.get("Person")(self._db)
        tmp = person.getdict_external_id2primary_account(
            person.const.externalid_fodselsnr)
        for k, value in tmp.items():
            key = (int(k[:6]), int(k[6:]))
            yield (key, value)

    def list_fs_values(self):
        for row in self._fs_db.person.list_uname():
            key = (int(row['fodselsdato']), int(row['personnr']))
            value = row['brukernavn']
            yield (key, value)

    def update_fs_value(self, key, value):
        dob, pnr = key
        self._fs_db.person.write_uname(dob, pnr, value)


class EmailSync(UsernameSync):
    """ Sync email addresses to FS. """

    name = "email"

    def list_crb_values(self):
        person = Factory.get("Person")(self._db)
        tmp = person.getdict_external_id2mailaddr(
            person.const.externalid_fodselsnr)
        for k, value in tmp.items():
            key = (int(k[:6]), int(k[6:]))
            yield (key, value)

    def list_fs_values(self):
        for row in self._fs_db.person.list_email():
            key = (int(row['fodselsdato']), int(row['personnr']))
            value = row['emailadresse']
            yield (key, value)

    def update_fs_value(self, key, value):
        dob, pnr = key
        self._fs_db.person.write_email(dob, pnr, value)


def get_fs_conn(args):
    """ Create FS database connection from *args*. """
    db = database.connect(
        user=args.db_user,
        service=args.db_service,
        DB_driver=getattr(cereconf, "DB_DRIVER_ORACLE", "cx_Oracle"),
    )
    return FS(db)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Update FS persons with Cerebrum data",
    )

    action_args = parser.add_argument_group(
        "Actions",
        "Select what to sync (at least one required).",
    )
    action_args.add_argument(
        "--username",
        dest="syncers",
        action="append_const",
        const=UsernameSync,
        help="Sync usernames",
    )
    action_args.add_argument(
        "--email",
        dest="syncers",
        action="append_const",
        const=EmailSync,
        help="Sync email addresses",
    )

    filter_args = parser.add_argument_group(
        "Filters",
        "Ignore specific attribute values during sync.",
    )
    # TODO: Would need some parsing for our current keys, which are tuples of
    # (fodselsdato, personnr)
    # filter_args.add_argument(
    #     "--key",
    #     action="append",
    #     dest="ignore_keys",
    #     help="Skip sync of keys matching %(metavar)s",
    #     metavar="KEY",
    # )
    # TODO: We may consider adding some more init-logic and adding separate
    # value filters for usernames and email addresses...
    filter_args.add_argument(
        "--ignore-value",
        action="append",
        dest="ignore_values",
        help="Skip sync of values matching %(metavar)s",
        metavar="VALUE",
    )

    db_args = parser.add_argument_group(
        "FS database",
        "Database connection options.",
    )
    db_user_default = getattr(cereconf, "FS_USER", None)
    db_user_hint = (
        " (default: %(default)s)" if db_user_default
        else " (required)"
    )
    db_args.add_argument(
        "--db-user",
        default=db_user_default,
        required=not db_user_default,
        help="Connect to FS as %(metavar)s" + db_user_hint,
        metavar="USER",
    )
    db_svc_default = getattr(cereconf, "FS_DATABASE_NAME", None)
    db_svc_hint = (
        " (default: %(default)s)" if db_svc_default
        else " (required)"
    )
    db_args.add_argument(
        "--db-service",
        default=db_svc_default,
        required=not db_svc_default,
        help="Connect to FS database %(metavar)s" + db_svc_hint,
        metavar="NAME",
    )
    argutils.add_commit_args(db_args)

    Cerebrum.logutils.options.install_subparser(parser)

    args = parser.parse_args(argv)
    with argutils.ParserContext(parser):
        if not args.syncers:
            raise ValueError("Must select at least one action!")

    Cerebrum.logutils.autoconf("cronjob", args)

    logger.info("Start %s", parser.prog)

    fs = get_fs_conn(args)
    crb = Factory.get('Database')()
    dryrun = not args.commit

    for cls in args.syncers:
        logger.info("Syncing %s (dryrun=%s)", cls.name, dryrun)
        cls(crb, fs, dryrun)(ignore_values=args.ignore_values)
        logger.info("Done syncing %s (dryrun=%s)", cls.name, dryrun)
        # Reset transaction between attribute syncs
        fs.db.rollback()

    logger.info("Done %s", parser.prog)


if __name__ == '__main__':
    main()
