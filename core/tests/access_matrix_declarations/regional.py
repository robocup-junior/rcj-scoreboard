"""The access matrix part for regions: founding one, its board, its elections and its bylaws.

The matrix world holds no region, so this part pins what somebody outside every region meets.
Who inside a region reaches what is tested in regional/tests/test_access.py.
"""

from __future__ import annotations

from core.tests.access_matrix_declarations.vocabulary import (
    G_BALLOT_BOX,
    G_PUBLIC,
    G_REGION_PEOPLE,
    G_REGION_PUBLIC,
    G_SIGNED_IN,
    G_SITE_ADMIN,
)

GLOBAL = {
    "regional:index": G_PUBLIC,  # the accredited regions; signed in, also those being founded
    "regional:start": G_SIGNED_IN,  # anybody with an account may propose a region
    "regional:profile": G_SIGNED_IN,  # the account's one profile, the same in every region
    "regional:ballot_roll": G_BALLOT_BOX,
    "regional:ballot_cast": G_BALLOT_BOX,
    "regional:ballot_list": G_BALLOT_BOX,
    "regional:region": G_REGION_PUBLIC,
    "regional:committee": G_REGION_PUBLIC,
    "regional:bylaws": G_REGION_PUBLIC,
    "regional:rules": G_REGION_PUBLIC,
    "regional:rule_graph": G_REGION_PUBLIC,
    "regional:election": G_REGION_PUBLIC,
    "regional:member_picture": G_REGION_PUBLIC,
    "regional:edit": G_REGION_PEOPLE,
    "regional:join": G_REGION_PEOPLE,
    "regional:founder_accept": G_REGION_PEOPLE,
    "regional:contact_public": G_REGION_PEOPLE,
    "regional:profile_picture": G_REGION_PEOPLE,  # the caller's own picture; nobody here has one
    "regional:institution_add": G_REGION_PEOPLE,
    "regional:invitation": G_PUBLIC,  # the mailed token is the credential; none here, a 400
    "regional:institution": G_REGION_PEOPLE,
    "regional:institution_ask": G_REGION_PEOPLE,
    "regional:institution_request": G_REGION_PEOPLE,
    "regional:institution_admin_remove": G_REGION_PEOPLE,
    "regional:institution_invite": G_REGION_PEOPLE,
    "regional:invitation_take_back": G_REGION_PEOPLE,
    "regional:institution_letter": G_REGION_PEOPLE,
    "regional:institution_scan_upload": G_REGION_PEOPLE,
    "regional:institution_scan": G_REGION_PEOPLE,
    "regional:institution_confirm": G_REGION_PEOPLE,
    "regional:team_add": G_REGION_PEOPLE,
    "regional:team_confirm": G_REGION_PEOPLE,
    "regional:review": G_REGION_PEOPLE,
    "regional:seat_add": G_REGION_PEOPLE,
    "regional:seat_end": G_REGION_PEOPLE,
    "regional:application": G_REGION_PEOPLE,
    "regional:bylaws_propose": G_REGION_PEOPLE,
    "regional:bylaws_draft_sent": G_REGION_PEOPLE,
    "regional:bylaws_draft_call": G_REGION_PEOPLE,
    "regional:bylaws_draft_discard": G_REGION_PEOPLE,
    "regional:rule_edit": G_REGION_PEOPLE,
    "regional:election_new": G_REGION_PEOPLE,
    "regional:election_stand": G_REGION_PEOPLE,
    "regional:election_endorse": G_REGION_PEOPLE,  # anybody with an account, in a region
    "regional:election_vote": G_REGION_PEOPLE,  # an open vote, cast by its fixed voters
    "regional:election_open": G_REGION_PEOPLE,
    "regional:election_close": G_REGION_PEOPLE,
    "regional:election_key": G_REGION_PEOPLE,
    "regional:election_key_register": G_REGION_PEOPLE,
    "regional:election_key_copy": G_REGION_PEOPLE,
    "regional:add": G_SITE_ADMIN,  # a site admin adds a region that already has a committee
    "regional:log": G_REGION_PEOPLE,
    "regional:institution_log": G_REGION_PEOPLE,
}
