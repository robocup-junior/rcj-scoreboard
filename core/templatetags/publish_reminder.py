from django import template
from django.template.loader import render_to_string

register = template.Library()


@register.simple_tag(takes_context=True)
def publish_reminder(context):
    """The "publish this change" dialog queued by a cancel (``soccer.publish.matches``): rendered
    once, on the next full page, and gone after it."""
    request = context.get("request")
    if request is None:
        return ""
    from soccer.publish.matches import pop_publish_reminder

    reminders = pop_publish_reminder(request)
    if not reminders:
        return ""
    return render_to_string("_publish_reminder.html", {"reminders": reminders}, request=request)
