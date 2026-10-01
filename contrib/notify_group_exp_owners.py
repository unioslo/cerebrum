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
"""
Script for notifying group owners about expiring groups.

The near future is defined using any number of time limits such that owners
are notified multiple times about the expiration. We keep track of this by
setting a trait on the groups whose owners have been notified. The trait has
a numval equal to how many days before expiry the notification was sent.

The script also does clean up of the trait, such that any group with the trait
that has an expire date further into the future has the trait removed if it is
outside the range of all limits, or updated to the nearest limit if it is in
range. This ensures that owners can be notified of the same group multiple
times. Traits are also removed when a group actually expires.
"""
from __future__ import (
    absolute_import,
    division,
    print_function,
    unicode_literals,
)

import argparse
import collections
import datetime
import logging
import os
import textwrap
from smtplib import SMTPException

import six

import cereconf
import Cerebrum.logutils
import Cerebrum.logutils.options
import Cerebrum.utils.email
from Cerebrum.Utils import Factory, NotSet
from Cerebrum.group.GroupRoles import GroupRoles
from Cerebrum.modules.email_report.plain_text_table import get_table
from Cerebrum.modules.email_report.utils import (
    create_html_message,
    get_account_email,
    timestamp_title,
    write_html_report,
)
from Cerebrum.modules.trait import trait_db
from Cerebrum.utils.argutils import add_commit_args
from Cerebrum.utils.argutils import codec_type
from Cerebrum.utils.date_compat import get_date
from Cerebrum.utils.funcwrap import memoize

logger = logging.getLogger(__name__)


DEFAULT_TEMPLATE_FOLDER = os.path.join(os.path.dirname(__file__),
                                       'statistics/templates')
TEMPLATE_NAME = 'group_expiring_table.html'
FROM_ADDRESS = 'noreply@usit.uio.no'
DEFAULT_ENCODING = 'utf-8'
DEFAULT_LANGUAGE = 'nb'
BRUKERINFO_GROUP_MANAGE_LINK = 'https://brukerinfo.uio.no/groups/?group='
INFO_LINK = (
    "https://www.uio.no/tjenester/it/brukernavn-passord/"
    "brukeradministrasjon/hjelp/grupper/rapportering/?"
)

TRANSLATION = {
    'en': {
        'title': (
            "Review of soon expiring groups you are administrating "
            "or moderating"
        ),
        'greeting': 'Hi,',
        'message': textwrap.dedent(
            """
            The following groups will expire in the near future.  If you want
            the groups to remain, please extend their expire date.  If you
            would like the group to expire, no action is needed.

            The groups can be managed with the account {}.  You are considered
            to be an administrator and/or a moderator of these groups because
            you are a direct administrator, a member of administrator group(s),
            or a member of moderator group(s) giving you that role.
            """
        ).strip(),
        'info_link': 'For more information go to the page ',
        'here': 'Automatisk rapportering av grupper.',
        'signature': 'Best regards,',
        'sender': 'IT Department, UiO',
        'manage': 'Manage group',
        'headers': collections.OrderedDict([
            ('group_name', 'Managed group'),
            ('expire_date', 'Expire date'),
            ('manage_link', 'Link to Brukerinfo'),
        ]),
    },
    'nb': {
        'title': (
            "Oversikt over grupper med kort utløpsdato du administrerer "
            "eller modererer"
        ),
        'greeting': 'Hei,',
        'message': textwrap.dedent(
            """
            Her følger en oversikt over grupper med utløpsdato i nærmeste
            fremtid.  Vennligst forleng utløpsdato om du ønsker å beholde dem.
            Hvis du vil at gruppene skal utløpe trenger du ikke foreta deg noe.

            Gruppene kan administrereres med kontoen {}.  Du blir regnet som
            administrator og/eller moderator for disse gruppene fordi du er
            satt som administrator, er medlem av administrator-gruppe(r), eller
            er medlem av moderator-gruppe(r) som gir deg den rollen.

            På UiO blir tilgang til nettsider og en del verktøy definert av
            gruppemedlemskap.  Det er derfor viktig at grupper vedlikeholdes
            kontinuerlig.
            """
        ).strip(),
        'info_link': 'For mer informasjon gå til ',
        'here': 'Automatisk rapportering av grupper.',
        'signature': 'Med vennlig hilsen,',
        'sender': 'IT-avdelingen, UiO',
        'manage': 'Administrer gruppe',
        'headers': collections.OrderedDict([
            ('group_name', 'Gruppe du administrerer'),
            ('expire_date', 'Utløpsdato'),
            ('manage_link', 'Link til Brukerinfo'),
        ]),
    },
    'nn': {
        'title': (
            "Oversikt over grupper med kort utløpsdato du administrerer "
            "eller modererer"
        ),
        'greeting': 'Hei,',
        'message': textwrap.dedent(
            """
            Her følgjer ei oversikt over alle grupper du kan administrerere med
            brukaren {}.  Du blir rekna som administrator og/eller moderator
            for desse gruppene fordi du er satt som administrator, er medlem av
            administrator-gruppe(r), eller er medlem av moderator-gruppe(r) som
            gir deg den rolla.

            På UiO blir tilgang til nettsider og ein del verktøy definert av
            gruppemedlemskap.  Det er derfor viktig at kun riktige personer er
            medlemmar i kvar gruppe.  Sjå over at medlemma er riktige, og fjern
            medlemmar som ikkje lenger skal vere med.
            """
        ).strip(),
        'info_link': 'For meir informasjon gå til sida ',
        'here': 'Automatisk rapportering av grupper.',
        'signature': 'Med vennleg helsing,',
        'sender': 'IT-avdelingen, UiO',
        'manage': 'Administrer gruppe',
        'headers': collections.OrderedDict([
            ('group_name', 'Gruppe du administrerer'),
            ('expire_date', 'Utløpsdato'),
            ('manage_link', 'Link til Brukerinfo'),
        ]),
    }
}


def write_plain_text_report(codec, translation=None,
                            expiring_groups=None,
                            account_name=None):
    def get_table_rows():
        keys = translation['headers'].keys()
        rows = [translation['headers'].values()]
        for group in expiring_groups:
            rows.append([group[k] for k in keys])
        return rows

    context = {
        'greeting': translation['greeting'],
        'message': translation['message'].format(account_name),
        'info_link': translation['info_link'],
        'here': translation['here'],
        'link': INFO_LINK,
        'table': get_table(get_table_rows()),
        'signature': translation['signature'],
        'sender': translation['sender'],
    }

    return textwrap.dedent(
        """
        {greeting}

        {message}

        {info_link}{here}: {link}

        {table}
        {signature}
        {sender}
        """
    ).rstrip().format(**context).encode(codec.name)


def send_mails(args, group_info_dict, translation, title):
    owner2groupids = group_info_dict['owner2groupids']
    owner2mail = group_info_dict['owner2mail']
    groupid2name = group_info_dict['groupid2name']
    groupid2expdate = group_info_dict['groupid2expdate']

    for account_name, groups in owner2groupids.items():
        email_address = owner2mail.get(account_name, None)
        if not email_address:
            logger.warning('No primary email for %s', account_name)
            continue

        expiring_groups = sorted(({
            'group_name': groupid2name[gr_id],
            'expire_date': groupid2expdate[gr_id],
            'manage_link': BRUKERINFO_GROUP_MANAGE_LINK + groupid2name[gr_id]
        } for gr_id in groups), key=lambda x: x['group_name'])

        html = write_html_report(
            TEMPLATE_NAME,
            args.template_folder,
            args.codec,
            title=title,
            translation=translation,
            expiring_groups=expiring_groups,
            info_link=INFO_LINK,
            account_name=account_name,
        )
        plain_text = write_plain_text_report(
            args.codec,
            translation=translation,
            expiring_groups=expiring_groups,
            account_name=account_name,
        )

        if args.print_messages:
            print(html)
            print(plain_text)

        message = create_html_message(html,
                                      plain_text,
                                      args.codec,
                                      subject=title,
                                      from_addr=FROM_ADDRESS,
                                      to_addrs=email_address)
        try:
            Cerebrum.utils.email.send_message(message, debug=not args.commit)
        except SMTPException:
            logger.warning("Failed to notify moderator with username %s",
                           account_name,
                           exc_info=True)


def get_expiring_groups(db, co, today, timelimits):
    gr = Factory.get('Group')(db)

    # Find the mods of the groups
    manual_group_types = list(
        co.GroupType(i) for i in cereconf.PERISHABLE_MANUAL_GROUP_TYPES)

    # tuples of (group_id, expire_date)
    all_groups = [
        (r['group_id'], get_date(r['expire_date']))
        for r in gr.search(group_type=manual_group_types, filter_expired=True)
    ]

    # Sort into buckets
    buckets = []
    for i in range(len(timelimits)):
        after = today if i == 0 else timelimits[i - 1]
        before = timelimits[i]
        buckets.append(set(
            group_id for group_id, expire_date in all_groups
            if expire_date is not None
            and after < expire_date
            and expire_date <= before
        ))

    return buckets


@memoize
def get_group_info(gr, group_id):
    gr.clear()
    gr.find(group_id)
    return gr.group_name, six.text_type(get_date(gr.expire_date))


def get_admin_mod_type(user):
    owner_type = None
    if user['admin_type']:
        owner_type = user['admin_type']
    elif user['moderator_type']:
        owner_type = user['moderator_type']
    return owner_type


def get_admin_mod_id(user):
    return user['admin_id'] if user['admin_id'] else user['moderator_id']


def get_admins_groups_emails(db, expiring_groups):
    gr = Factory.get('Group')(db)
    co = Factory.get('Constants')(db)
    ac = Factory.get('Account')(db)
    pe = Factory.get('Person')(db)

    # Cache owner and group info
    owner2groupids = {}
    owner2mail = {}
    groupid2name = {}
    groupid2expdate = {}

    def cache_owner_groups_and_email(account_id, group_id):
        email = get_account_email(co, ac, account_id)
        account_name = ac.account_name
        if email:
            owner2mail[account_name] = email
        else:
            # No way to contact this person, go to next group
            # member
            return
        grname, exp_date = get_group_info(gr, group_id)
        if account_name in owner2groupids:
            owner2groupids[account_name].add(group_id)
        else:
            owner2groupids[account_name] = {group_id, }
        groupid2name[group_id] = grname
        groupid2expdate[group_id] = exp_date
        return

    roles = GroupRoles(db)
    admins = (roles.search_admins(group_id=expiring_groups)
              + roles.search_moderators(group_id=expiring_groups))

    for admin in admins:
        gr_id = admin['group_id']
        type = get_admin_mod_type(admin)
        if type == co.entity_group:
            for row in gr.search_members(
                    group_id=get_admin_mod_id(admin),
                    member_type=(co.entity_account, co.entity_person)
            ):
                if row['member_type'] == co.entity_account:
                    ac_id = row['member_id']
                    cache_owner_groups_and_email(ac_id, gr_id)

                elif row['member_type'] == co.entity_person:
                    pe.clear()
                    pe.find(row['member_id'])
                    ac_id = pe.get_primary_account()
                    if ac_id is not None:
                        cache_owner_groups_and_email(ac_id, gr_id)

        elif type == co.entity_account:
            ac_id = get_admin_mod_id(admin)
            cache_owner_groups_and_email(ac_id, gr_id)

        elif type == co.entity_person:
            pe.clear()
            pe.find(get_admin_mod_id(admin))
            ac_id = pe.get_primary_account()
            if ac_id is not None:
                cache_owner_groups_and_email(ac_id, gr_id)

        else:
            raise ValueError(
                "Unknown admin/moderator type '{}'".format(type))
    return {
        'owner2groupids': owner2groupids,
        'owner2mail': owner2mail,
        'groupid2name': groupid2name,
        'groupid2expdate': groupid2expdate,
    }


def make_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '-e', '--encoding',
        dest='codec',
        default=DEFAULT_ENCODING,
        type=codec_type,
        help="html encoding, defaults to %(default)s",
    )
    parser.add_argument(
        '-t', '--template-folder',
        default=DEFAULT_TEMPLATE_FOLDER,
        help='Path to the template folder',
    )

    limits = parser.add_argument_group(
        "Limits",
        "Time limits to send warnings for (use multiple --limit arguments)"
    )
    limits.add_argument(
        '--limit',
        required=True,
        type=int,
        action='append',
        help='Time until expire date in days',
    )

    test_group = parser.add_argument_group(
        'Testing',
        'Arguments useful when testing',
    )
    test_group.add_argument(
        '-p', '--print-messages',
        action='store_true',
        help='Print messages to console'
    )

    add_commit_args(parser, commit_desc='Send emails to group owners')
    return parser


def main(inargs=None):
    # Parse arguments
    parser = make_parser()

    # Setup logging
    Cerebrum.logutils.options.install_subparser(parser)
    args = parser.parse_args(inargs)
    Cerebrum.logutils.autoconf('cronjob', args)

    # Do the main logic of the script
    logger.info("Start %s", parser.prog)
    logger.debug("args: %s", repr(args))

    db = Factory.get('Database')()
    db.cl_init(change_program=parser.prog)
    co = Factory.get('Constants')(db)

    # Find owners of groups expiring between for each timeframe
    # between two limits
    today = datetime.date.today()
    limit_days = sorted(args.limit)
    limits = [
        today + datetime.timedelta(days=i) for i in limit_days
    ]

    logger.info("Finding expiring groups")
    expiring = get_expiring_groups(
        db,
        co,
        today,
        limits,
    )

    # Filter out groups that have already been notified
    gr = Factory.get('Group')(db)

    def filter_with_trait(groups, numval_max=NotSet):
        kwargs = {
            'code': co.trait_group_expire_notify,
            'entity_type': gr.entity_type,
        }
        if numval_max is not NotSet:
            # Needs +1 because numval_max is non-inclusive
            kwargs['numval_max'] = numval_max + 1
        notified_groups = set(
            row['entity_id'] for row in
            trait_db.search_traits(db, **kwargs) if
            row['entity_type'] == co.entity_group
        )
        return groups - notified_groups

    # Remove those that have gotten a warning as recently or
    # more recently than their time limit group
    logger.info("Filtering out groups that have been notified")
    for i in range(len(expiring)):
        trait_max = NotSet if i == len(expiring) - 1 else limit_days[i]
        expiring[i] = filter_with_trait(expiring[i], trait_max)
        if i == 0:
            logger.info("Found %d groups expiring before %s",
                        len(expiring[i]), str(limits[i]))
        else:
            logger.info("Found %d groups expiring between %s and %s",
                        len(expiring[i]), str(limits[i - 1]), str(limits[i]))

    # Set traits on the groups whose admins have been notified
    logger.info("Setting traits on groups to notify")
    for i, g in enumerate(expiring):
        trait_val = limit_days[i]
        for group_id in g:
            gr.clear()
            gr.find(group_id)
            gr.populate_trait(co.trait_group_expire_notify, numval=trait_val)
            gr.write_db()
            logger.debug("Set trait (numval=%d) for group id %s",
                         trait_val, group_id)

    # Get the emails of the group admins and notify them
    for i, g in enumerate(expiring):
        if len(g) == 0:
            continue
        logger.info("Finding emails to admins")
        emails = get_admins_groups_emails(db, g)
        if i == 0:
            logger.info("Notifying admins of groups expiring before %s",
                        str(limits[i]))
        else:
            logger.info("Notifying admins of groups expiring between %s and %s",
                        str(limits[i - 1]), str(limits[i]))
        send_mails(args,
                   emails,
                   TRANSLATION[DEFAULT_LANGUAGE],
                   timestamp_title(TRANSLATION[DEFAULT_LANGUAGE]['title']))

    # Remove/update traits for notified groups where the expire date has been
    # extended, so that the group can be notified again in the future.
    # Also remove traits from expired groups.
    logger.info("Cleaning up traits for groups where admins have taken action")
    groups_with_expiring_trait = list((i['entity_id'], i['numval']) for i in
                                      gr.list_traits(
                                          code=co.trait_group_expire_notify)
                                      if i['entity_type'] == co.entity_group)
    for group_id, numval in groups_with_expiring_trait:
        gr.clear()
        gr.find(group_id)
        expire_date = get_date(gr.expire_date)
        if not expire_date or expire_date < today:
            gr.delete_trait(co.trait_group_expire_notify)
            logger.debug("Removed trait for expired group id %s", group_id)
            continue
        days_remaining = (expire_date - today).days
        if days_remaining > numval:
            trait_val = NotSet
            # Find the next highest applicable limit
            for i in limit_days:
                if i > days_remaining:
                    trait_val = i
                    break
            if trait_val is NotSet:
                gr.delete_trait(co.trait_group_expire_notify)
                logger.debug("Removed trait for group id %s", group_id)
            else:
                gr.populate_trait(co.trait_group_expire_notify,
                                  numval=trait_val)
                gr.write_db()
                logger.debug("Updated trait for group id %s from %d to %d",
                             group_id, numval, trait_val)

    # Commit or rollback
    if args.commit:
        logger.info("Committing changes")
        db.commit()
    else:
        db.rollback()
        logger.info("Changes rolled back (dryrun)")

    logger.info("Done %s", parser.prog)


if __name__ == '__main__':
    main()
