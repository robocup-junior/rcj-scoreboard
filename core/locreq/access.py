"""Who may open and who may change the venue requirements.

The organizers (hosts and holders of ``Cap.TOURNAMENT_VOLUNTEERS_MANAGE``) build the levels,
name the editors, keep the item list and tick the order list. An editor of a node changes the
lines, areas and team numbers of that node and of everything below it. Everyone who may open
the pages reads everything.
"""

from core.locreq.models import ReqEditor, ReqNode
from core.roles import Cap


def is_organizer(staff) -> bool:
    return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps()


def editor_node_ids(user, tournament) -> frozenset[int]:
    """The nodes ``user`` was named editor of (not the ones below them)."""
    if not user.is_authenticated:
        return frozenset()
    return frozenset(
        ReqEditor.objects.filter(user=user, node__tournament=tournament).values_list(
            "node_id", flat=True
        )
    )


def may_edit(tree, node: ReqNode, editor_ids: frozenset[int]) -> bool:
    """``node`` or a node above it is one the caller is editor of."""
    if not editor_ids:
        return False
    return node.pk in editor_ids or any(n.pk in editor_ids for n in tree.ancestors(node))
