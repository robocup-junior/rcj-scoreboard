"""What the bylaws pages show of the election rules (``regional.rules``)."""

from django import template

from regional.bylaws import template as bylaws_template
from regional.models import BylawsVersion
from regional.rules import defaults
from regional.rules.sentences import sentence

register = template.Library()


@register.simple_tag
def rule_changes(version: BylawsVersion):
    """The election rules ``version`` changes, each with its old and new sentence, compared
    with the version that was adopted before it (the default rules when there is none)."""
    before = (
        BylawsVersion.objects.filter(
            region_id=version.region_id,
            state=BylawsVersion.State.ADOPTED,
            number__lt=version.number,
        )
        .order_by("-number")
        .first()
    )
    return bylaws_template.rule_changes(before.rules if before else {}, version.rules)


@register.simple_tag
def rule_rows(version: BylawsVersion):
    """Every election rule as ``version`` has it: the rule, its sentence, and whether the
    board changed it from the default."""
    return [
        {
            "rule": rule,
            "sentence": sentence(rule.key, defaults.graph_of(version.rules, rule.key)),
            "own": not defaults.is_default(rule.key, defaults.graph_of(version.rules, rule.key)),
        }
        for rule in defaults.RULES
    ]
