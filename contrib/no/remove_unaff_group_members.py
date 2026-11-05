#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright 2019-2023 University of Oslo, Norway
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
"""Remove group memberships for accounts of unaffiliated persons

This is done in the following steps:
 1. Check if the person has affiliations.
 2. If not, get all accounts owned by this person.
 3. Remove all those accounts from all groups except the account's
    default file group
    - Leave memberships to groups with types other than manual or unknown
      alone.

"""
from __future__ import (
    absolute_import,
    division,
    print_function,
    unicode_literals,
)

import argparse
import datetime
import logging

from Cerebrum import logutils
from Cerebrum.Utils import Factory
from Cerebrum.utils.argutils import add_commit_args
from Cerebrum.utils.date_compat import get_date
from Cerebrum.group.GroupRoles import GroupRoles


def remove_persons(database, logger, posix_user2gid, grace_period):
    """Remove accounts of unaffiliated persons from specific groups

    :type database: Cerebrum.CLDatabase.CLDatabase
    :type logger: logging.Logger
    :param dict posix_user2gid: mapping account id to default file group
    :param int grace_period: grace period in days
    """
    group = Factory.get('Group')(database)
    account = Factory.get('Account')(database)
    const = Factory.get('Constants')(database)
    roles = GroupRoles(database)

    # Group types to remove members from
    group_type_remove_members = (
        int(const.group_type_manual),
        int(const.group_type_unknown),
    )

    # Cache group type of all groups
    logger.info("Caching group types of all groups")
    group_type = cache_group_types(group)

    # Find all person affiliations and filter by deletion date
    logger.info("Finding unaffiliated persons outside grace period")
    person_cache = cache_person_affs(database)

    filtered_persons = set()
    for pid, aff_del_dates in person_cache.items():
        if None in aff_del_dates:
            continue
        if not any(delete_date > datetime.date.today() -
                   datetime.timedelta(days=grace_period)
                   for delete_date in aff_del_dates):
            filtered_persons.add(pid)

    # Find the accounts of those persons
    logger.info("Finding accounts owned by those persons")
    potential_accs = set()
    for row in account.search(owner_id=filtered_persons):
        potential_accs.add(row['account_id'])

    # Find the group memberships and roles of those accounts and remove them
    if potential_accs:
        remove_role(account, group, const, logger, 'member',
                    group.search_members(member_id=potential_accs,
                                         member_type=const.entity_account),
                    'member_id', group.remove_member_from_group,
                    posix_user2gid, group_type, group_type_remove_members)
        remove_role(account, group, const, logger, 'admin',
                    roles.search_admins(admin_id=potential_accs,
                                        include_group_name=True),
                    'admin_id', roles.remove_admin_from_group,
                    posix_user2gid, group_type, group_type_remove_members)
        remove_role(account, group, const, logger, 'moderator',
                    roles.search_moderators(moderator_id=potential_accs,
                                            include_group_name=True),
                    'moderator_id', roles.remove_moderator_from_group,
                    posix_user2gid, group_type, group_type_remove_members)
    else:
        logger.info("No accounts found. All is well.")


def remove_role(account, group, const, logger, role_name, rows, id_key,
                remove_func, posix_user2gid, group_type,
                group_type_remove_members):
    """Remove accounts from all groups where they hold the given relation.
    """
    accounts_affected = set()
    groups_affected = set()
    for row in rows:
        entity_id = int(row[id_key])
        group_id = int(row['group_id'])
        # Skip default file group
        if entity_id in posix_user2gid and group_id == posix_user2gid[entity_id]:
            continue
        # Skip groups of the wrong type
        if group_type[group_id] not in group_type_remove_members:
            continue

        group.clear()
        group.find(group_id)
        gname = group.get_name(const.group_namespace)
        account.clear()
        account.find(entity_id)
        uname = account.get_name(const.account_namespace)
        logger.info("Remove account %s as %s from group %s",
                    uname, role_name, gname)
        accounts_affected.add(entity_id)
        groups_affected.add(group_id)
        remove_func(entity_id, group_id)
    logger.info("Removed %i accounts as %s from %i groups",
                len(accounts_affected), role_name, len(groups_affected))


def cache_group_types(gr):
    """Make a cache of group id to group type

    We want to use this for filtering based on group types
    """
    group_dict = {}
    for row in gr.search(filter_expired=False):
        group_dict[row["group_id"]] = row["group_type"]
    return group_dict


def cache_person_affs(database):
    """Make a cache of the delete dates of all person affiliations

    :type database: Cerebrum.CLDatabase.CLDatabase
    :return dict: mapping person id to delete date of affs
    """
    person = Factory.get('Person')(database)
    person_affs = {}
    for row in person.list_affiliations(include_deleted=True):
        pid = int(row['person_id'])
        if pid not in person_affs:
            person_affs[pid] = set()
        delete_date = get_date(row['deleted_date'])
        person_affs[pid].add(delete_date)
    return person_affs


def cache_posix_dfgs(database):
    """Map account id to posix group id

    :type database: Cerebrum.CLDatabase.CLDatabase
    :return dict: mapping account id to default file group
    """
    posix_user = Factory.get('PosixUser')(database)
    posix_users = posix_user.list_posix_users()
    posix_user2gid = {}
    for row in posix_users:
        posix_user2gid[int(row['account_id'])] = int(row['gid'])
    return posix_user2gid


def main(inargs=None):
    """Parse arguments and run corresponding functions

    :param inargs: arguments to the parser
    """
    logger = logging.getLogger(__name__)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '-g', '--grace',
        type=int,
        default=0,
        help="Grace period for person affiliations in days (default: 0)")
    add_commit_args(parser)

    logutils.options.install_subparser(parser)
    args = parser.parse_args(inargs)
    logutils.autoconf('cronjob', args)

    logger.info("Starting program '%s'", parser.prog)
    logger.info('args: %r', args)

    database = Factory.get('Database')()
    database.cl_init(change_program=parser.prog)

    # Cache default file group of users
    logger.info('Caching default file groups of users')
    posix_user2gid = cache_posix_dfgs(database)
    remove_persons(database, logger, posix_user2gid, args.grace)

    if args.commit:
        logger.info('Committing changes to database')
        database.commit()
    else:
        logger.info('Rolling back changes')
        database.rollback()

    logger.info("Finished program '%s'", parser.prog)


if __name__ == '__main__':
    main()
