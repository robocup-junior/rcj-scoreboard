from django.urls import path

from regional.views import (
    application,
    ballots,
    bylaws,
    committee,
    elections,
    existing,
    founding,
    institutions,
    invitations,
    keys,
    log,
    review,
    rules,
    teams,
)

app_name = "regional"

_ELECTION = "<slug:slug>/elections/<int:pk>/"
_INSTITUTION = "<slug:slug>/institutions/<int:pk>/"

urlpatterns = [
    path("", founding.IndexView.as_view(), name="index"),
    path("start/", founding.StartView.as_view(), name="start"),
    path("profile/", founding.ProfileView.as_view(), name="profile"),
    path("profile/picture/", founding.ProfilePictureView.as_view(), name="profile_picture"),
    # Where a ballot is fetched, sent and checked. Addressed by the election's public id and
    # answered without looking at who asks (regional.views.ballots).
    path("ballot/<uuid:uid>/roll/", ballots.roll, name="ballot_roll"),
    path("ballot/<uuid:uid>/cast/", ballots.cast, name="ballot_cast"),
    path("ballot/<uuid:uid>/ballots/", ballots.ballots, name="ballot_list"),
    # The accept page of a mailed invitation: ``?token=`` is the credential.
    path("invitation/", invitations.InvitationView.as_view(), name="invitation"),
    path("add/", existing.AddRegionView.as_view(), name="add"),
    path("<slug:slug>/", founding.RegionView.as_view(), name="region"),
    path("<slug:slug>/log/", log.RegionLogView.as_view(), name="log"),
    path("<slug:slug>/edit/", founding.RegionEditView.as_view(), name="edit"),
    path("<slug:slug>/join/", founding.JoinView.as_view(), name="join"),
    path(
        "<slug:slug>/founders/<int:pk>/accept/",
        founding.FounderAcceptView.as_view(),
        name="founder_accept",
    ),
    path("<slug:slug>/contact/", founding.ContactPublicView.as_view(), name="contact_public"),
    path(
        "<slug:slug>/people/<int:pk>/picture/",
        founding.MemberPictureView.as_view(),
        name="member_picture",
    ),
    path(
        "<slug:slug>/institutions/add/",
        institutions.InstitutionAddView.as_view(),
        name="institution_add",
    ),
    path(_INSTITUTION, institutions.InstitutionView.as_view(), name="institution"),
    path(_INSTITUTION + "log/", log.InstitutionLogView.as_view(), name="institution_log"),
    path(_INSTITUTION + "ask/", institutions.InstitutionAskView.as_view(), name="institution_ask"),
    path(
        _INSTITUTION + "requests/<int:row>/",
        institutions.InstitutionRequestView.as_view(),
        name="institution_request",
    ),
    path(
        _INSTITUTION + "admins/<int:row>/remove/",
        institutions.InstitutionAdminRemoveView.as_view(),
        name="institution_admin_remove",
    ),
    path(
        _INSTITUTION + "invite/",
        institutions.InstitutionInviteView.as_view(),
        name="institution_invite",
    ),
    path(
        "<slug:slug>/invitations/<int:pk>/take-back/",
        invitations.TakeBackView.as_view(),
        name="invitation_take_back",
    ),
    path(
        _INSTITUTION + "letter/", institutions.LetterSignView.as_view(), name="institution_letter"
    ),
    path(
        _INSTITUTION + "letter/upload/",
        institutions.LetterScanUploadView.as_view(),
        name="institution_scan_upload",
    ),
    path(
        _INSTITUTION + "letter/scan/",
        institutions.LetterScanView.as_view(),
        name="institution_scan",
    ),
    path(
        _INSTITUTION + "confirm/",
        institutions.InstitutionConfirmView.as_view(),
        name="institution_confirm",
    ),
    path("<slug:slug>/teams/add/", teams.TeamAddView.as_view(), name="team_add"),
    path(
        "<slug:slug>/teams/<int:pk>/confirm/",
        teams.TeamConfirmView.as_view(),
        name="team_confirm",
    ),
    path("<slug:slug>/review/", review.ReviewView.as_view(), name="review"),
    path("<slug:slug>/committee/", committee.CommitteeView.as_view(), name="committee"),
    path("<slug:slug>/committee/add/", committee.SeatAddView.as_view(), name="seat_add"),
    path("<slug:slug>/committee/<int:pk>/end/", committee.SeatEndView.as_view(), name="seat_end"),
    path("<slug:slug>/application/", application.ApplicationView.as_view(), name="application"),
    path("<slug:slug>/bylaws/", bylaws.BylawsView.as_view(), name="bylaws"),
    path("<slug:slug>/bylaws/propose/", bylaws.DraftView.as_view(), name="bylaws_propose"),
    path("<slug:slug>/bylaws/draft/sent/", bylaws.SentView.as_view(), name="bylaws_draft_sent"),
    path("<slug:slug>/bylaws/draft/call/", bylaws.CallView.as_view(), name="bylaws_draft_call"),
    path(
        "<slug:slug>/bylaws/draft/discard/",
        bylaws.DiscardView.as_view(),
        name="bylaws_draft_discard",
    ),
    path("<slug:slug>/bylaws/rules/", rules.RulesView.as_view(), name="rules"),
    path("<slug:slug>/bylaws/rules/<slug:rule>/", rules.RuleGraphView.as_view(), name="rule_graph"),
    path(
        "<slug:slug>/bylaws/draft/rules/<slug:rule>/",
        rules.RuleEditView.as_view(),
        name="rule_edit",
    ),
    path("<slug:slug>/elections/new/", elections.NewView.as_view(), name="election_new"),
    path(_ELECTION, elections.ElectionView.as_view(), name="election"),
    path(_ELECTION + "stand/", elections.StandView.as_view(), name="election_stand"),
    path(_ELECTION + "endorse/", elections.EndorseView.as_view(), name="election_endorse"),
    path(_ELECTION + "vote/", elections.VoteView.as_view(), name="election_vote"),
    path(_ELECTION + "open/", elections.OpenView.as_view(), name="election_open"),
    path(_ELECTION + "close/", elections.CloseView.as_view(), name="election_close"),
    path(_ELECTION + "key/", keys.KeyView.as_view(), name="election_key"),
    path(_ELECTION + "key/register/", keys.RegisterView.as_view(), name="election_key_register"),
    path(_ELECTION + "key/copy/", keys.CopyView.as_view(), name="election_key_copy"),
]
