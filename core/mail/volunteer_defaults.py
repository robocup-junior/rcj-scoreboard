"""The volunteer mail as the app writes it: ``purpose -> (name, subject, html body)``. An
organizer changes a tournament's own copy under Messages, Templates.

``first_name`` and ``last_name`` are the applicant's; ``my_page_url`` is the address the mail
sends its reader to. The other placeholders are filled in by whoever sends the mail
(``core.mail.volunteer_texts.FILLS``). One that has nothing to say is empty, and a paragraph left
empty is not sent, so a text can hold a sentence that only some readers get:

- ``leagues``: what they chose; ``league_name``: their league or General Volunteers;
  ``role_names`` and ``role_details``: their role and what it involves;
- ``question``: what a decider needs to know; ``reason``: why it was withdrawn;
- ``next_step``: what follows an acceptance; ``letter_note`` and ``registered_note``: about the
  visa letter and the registration; ``registration_note``: a bed needs a complete registration;
- ``due_date``, ``dates``, ``nights``, ``place``, ``check_in``, ``check_out``, ``bed_details``;
- ``chat_note``: the tournament's Discord; ``waiting`` and ``count``: the digest.
"""

from django.utils.translation import gettext_noop as _

from core.mail.models import MailTemplate

Purpose = MailTemplate.Purpose

VOLUNTEER_DEFAULTS = {
    Purpose.DRAFT_REMINDER: (
        "Finish your application",  # not translated
        _("Reminder: complete your volunteer application for ${tournament_name}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>We noticed that you have started a volunteer application for ${tournament_name}, "
            "but it has not yet been submitted.</p>"
            "<p>To be considered, please complete and submit it here: ${my_page_url}</p>"
            "<p>${due_date}</p>"
            "<p>If you have any questions, please don't hesitate to reach out.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.APPLICATION_RECEIVED: (
        "Application received",  # not translated
        _("Your application for ${tournament_name} has been received"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Thank you for completing and submitting your volunteer application for "
            "${tournament_name}!</p>"
            "<p>${leagues}</p>"
            "<p>We have received your application and it is now under review. We will carefully "
            "consider your experience and preferences, and email you as soon as a decision has "
            "been made. Please wait for our decision before you book travel.</p>"
            "<p>You can see or change your application here: ${my_page_url}</p>"
            "<p>If you have any questions, please don't hesitate to reach out.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.INFO_NEEDED: (
        "More information needed",  # not translated
        _("Your application for ${tournament_name}: we need more information"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Thank you for applying to volunteer at ${tournament_name}. Before we can make a "
            "decision, we need to know:</p>"
            "<p>${question}</p>"
            "<p>Please answer on your volunteer page: ${my_page_url}</p>"
            "<p>Your application stays open in the meantime.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.WAITLISTED: (
        "Waiting list",  # not translated
        _("${tournament_name}: volunteer application update"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Thank you for your interest in volunteering at ${tournament_name}.</p>"
            "<p>After reviewing your application, we have placed you on the volunteer waiting "
            "list. Our call for volunteers was very competitive, and we are currently at capacity "
            "for the number of volunteers we can accept.</p>"
            "<p>If any confirmed volunteers are unable to attend, we may accept additional "
            "volunteers from the waiting list. However, please note that we are unable to "
            "guarantee accommodation for volunteers on the waiting list or generate visa letters "
            "until your application has been accepted.</p>"
            "<p>If you are travelling with a team, please complete your registration with your "
            "team rather than waiting for a volunteer registration. We compare our waiting list "
            "with the team registrations, so we know who will already be at the tournament.</p>"
            "<p>${chat_note}</p>"
            "<p>We appreciate the time and effort you put into your application, and we will "
            "contact you if a volunteer place becomes available.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.ACCEPTED: (
        "Accepted",  # not translated
        _("Welcome to ${tournament_name}!"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Welcome to RoboCupJunior! We're excited to have you join us as a volunteer at "
            "${tournament_name}.</p>"
            "<p>Your application has been accepted.</p>"
            "<p>League: ${league_name}<br>Role: ${role_names}</p>"
            "<p>${next_step}</p>"
            "<p>${chat_note}</p>"
            "<p>Your volunteer page: ${my_page_url}</p>"
            "<p>We'll be in touch with more details soon.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.ROLE_ASSIGNED: (
        "Your role",  # not translated
        _("Your role at ${tournament_name}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>You now have a role at ${tournament_name}.</p>"
            "<p>League: ${league_name}<br>Role: ${role_names}</p>"
            "<p>${role_details}</p>"
            "<p>Sign in with this email address and open ${my_page_url}</p>"
            "<p>If this role doesn't suit you, please reply to this email.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.REJECTED: (
        "Not accepted",  # not translated
        _("Your volunteer application for ${tournament_name}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Thank you for applying to volunteer at ${tournament_name}.</p>"
            "<p>Unfortunately, after reviewing your application, we are unable to accept you as a "
            "volunteer this time.</p>"
            "<p>${chat_note}</p>"
            "<p>We appreciate the time and effort you put into your application, and we hope you "
            "will consider applying again for a future tournament.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.WITHDRAWN: (
        "Withdrawn",  # not translated
        _("Your application for ${tournament_name} has been withdrawn"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Your volunteer application for ${tournament_name} has now been withdrawn.</p>"
            "<p>${reason}</p>"
            "<p>Any accommodation request has been cancelled too. If this is a mistake, please "
            "reply to this email as soon as possible.</p>"
            "<p>Thank you for your interest, and we hope to see you at a future RoboCup tournament.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.CVENT_INVITED: (
        "Register in Cvent",  # not translated
        _("${tournament_name}: complete your registration"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>We have now processed your application for the RoboCup registration system.</p>"
            "<p>You will shortly receive an email from Cvent with a direct link to register. "
            "Please check your spam folder if you can't find it.</p>"
            "<p>${due_date}</p>"
            "<p>${letter_note}</p>"
            "<p>If you are travelling with a team, you must register with your team instead.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.REGISTRATION_REMINDER: (
        "Registration reminder",  # not translated
        _("Reminder: register for ${tournament_name} by ${due_date}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>Registration for ${tournament_name} closes on ${due_date}, and we can't yet see "
            "yours.</p>"
            "<p>Please complete it using the email from Cvent. Visa letters and beds are only "
            "confirmed once you have registered.</p>"
            "<p>If you can no longer attend, please reply to this email or withdraw your "
            "application on your volunteer page: ${my_page_url}</p>"
            "<p>If you have any questions, please don't hesitate to reach out.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.ACCOMMODATION_FORM: (
        "Confirm accommodation",  # not translated
        _("Please confirm your accommodation for ${tournament_name} by ${due_date}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>We have arranged shared volunteer accommodation for ${tournament_name}, "
            "${dates}.</p>"
            "<p>${registration_note}</p>"
            "<p>Please confirm by ${due_date} whether you still need a bed, and give us your "
            "travel details: ${my_page_url}</p>"
            "<p>Accommodation outside these dates is not available.</p>"
            "<p>If you can no longer attend, please reply to this email or withdraw your "
            "application on your volunteer page.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.ACCOMMODATION_REMINDER: (
        "Accommodation reminder",  # not translated
        _("Reminder: confirm your accommodation for ${tournament_name}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>${reason}</p>"
            "<p>Please tell us by ${due_date} which of these applies to you: ${my_page_url}</p>"
            "<ol><li>I am coming and need accommodation.</li>"
            "<li>I am coming and don't need accommodation.</li>"
            "<li>I can no longer come.</li></ol>"
            "<p>If we don't hear from you, we may have to release your bed.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.ACCOMMODATION_CONFIRMED: (
        "Accommodation confirmed",  # not translated
        _("Your accommodation at ${tournament_name} is confirmed"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>We are pleased to confirm your volunteer accommodation for "
            "${tournament_name}.</p>"
            "<p>Where: ${place}<br>Check-in: ${check_in}<br>Check-out: ${check_out}<br>"
            "${nights}</p>"
            "<p>${bed_details}</p>"
            "<p>You can see this on your volunteer page: ${my_page_url}</p>"
            "<p>Thank you again for volunteering. We are looking forward to welcoming you!</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.BED_WAITLISTED: (
        "No bed",  # not translated
        _("Your accommodation request for ${tournament_name}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>${reason}</p>"
            "<p>You are still a volunteer at ${tournament_name}.</p>"
            "<p>If you can no longer attend, please reply to this email.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.CVENT_REGISTERED: (
        "Registered, and visa letter",  # not translated
        _("${news} ${tournament_name}"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>${registered_note}</p>"
            "<p>${letter_note}</p>"
            "<p>Your volunteer page: ${my_page_url}</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.CHECKIN_TOMORROW: (
        "Check-in tomorrow",  # not translated
        _("Tomorrow at ${tournament_name}: where to check in"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>You said you would help at ${tournament_name} tomorrow, ${dates}. Please check in "
            "when you arrive.</p>"
            "<p>Where: ${place}<br>When: ${check_in}</p>"
            "<p>Your volunteer page: ${my_page_url}</p>"
            "<p>If you can no longer come, please reply to this email so that we can find someone "
            "else.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.CHECKIN_MISSING: (
        "Not checked in yet",  # not translated
        _("${tournament_name}: please check in"),
        _(
            "<p>Dear ${first_name},</p>"
            "<p>You said you would help at ${tournament_name} today, ${dates}, and you are not "
            "checked in yet.</p>"
            "<p>If you are here, please check in now. If you are on your way, check in when you "
            "arrive.</p>"
            "<p>Where: ${place}</p>"
            "<p>If you can't come, please reply to this email as soon as you can.</p>"
            "<p>Best regards,<br>The ${tournament_name} volunteer team</p>"
        ),
    ),
    Purpose.PENDING_APPROVALS: (
        "Applications waiting",  # not translated
        _("Applications waiting for you (${count}): ${tournament_name}"),
        _("<p>Hello,</p><p>${waiting}</p><p>Decide here: ${my_page_url}</p>"),
    ),
    Purpose.NEW_COMMENT: (
        "New note",  # not translated
        _("New note on an application: ${tournament_name}"),
        _(
            "<p>Hello,</p>"
            "<p>There is a new note on ${first_name} ${last_name}'s application to volunteer at "
            "${tournament_name}.</p>"
            "<p>Read it here: ${my_page_url}</p>"
        ),
    ),
    Purpose.NOTICE_CHANGED: (
        "Privacy notice changed",  # not translated
        _("The privacy notice of ${tournament_name} changed"),
        _(
            "<p>Hi ${first_name},</p>"
            "<p>The privacy notice of <strong>${tournament_name}</strong> changed since you "
            'confirmed it. Read the new text and confirm it on your page "Your data": '
            "${my_page_url}</p>"
        ),
    ),
}
