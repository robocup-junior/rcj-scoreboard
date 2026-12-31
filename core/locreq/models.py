"""Venue requirements: what league committees ask the organizers to provide at the venue (#858).

The requirements hang on one tree of levels per tournament (``ReqNode``): the whole venue, its
branches and groups, the leagues, and each league's competition areas. A line (``ReqLine``) sits
on one node and reaches that node, every league below it or every competition area below it; a
node it reaches can differ from it or switch it off (``ReqDifference``), down to one single area.
``core.locreq.totals`` counts the lines; nothing counted is stored.

The tables from ``ReqNote`` down belong to later steps of #858 (notes and suggestions, sharing,
the floor plan). They are here so that the data structure is laid out once; their pages follow.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from core.locreq.text import counting

_USER = settings.AUTH_USER_MODEL
_QUANTITY = {"max_digits": 10, "decimal_places": 2}
MAX_COUNT = 999  # of one competition area; far above any venue, and it bounds what a page counts
_METRES = {"max_digits": 7, "decimal_places": 2, "null": True, "blank": True}
# A total of an order row as it was when the row was ticked: wide enough for the largest numbers
# the fields above take.
_TOTAL = {"max_digits": 40, "decimal_places": 2, "null": True, "blank": True}


def _by(**kwargs):
    """An account that did something: kept when the account goes, emptied instead."""
    return models.ForeignKey(
        _USER, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


class ReqNode(models.Model):
    """One node of the tree: a level, a league or a competition area of a league.

    A competition area (a field, an arena, a stage) is built ``count`` times. An area below
    another area is the same area built differently (for another division): it takes the lines
    of the area above it and has its own count.
    """

    class Kind(models.TextChoices):
        LEVEL = "level", "Level"
        LEAGUE = "league", "League"
        AREA = "area", "Competition area"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="req_nodes"
    )
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="children"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    name = models.CharField(max_length=120)
    short_name = models.CharField(
        max_length=20,
        blank=True,
        help_text="Names what only this league uses on the order list, as in “HSL goal”.",
    )
    position = models.PositiveIntegerField(default=0)
    count = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_COUNT)],
        help_text="How many of it are built.",
    )
    count_min = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(MAX_COUNT)],
        help_text="The fewest the league can run with.",
    )
    length_m = models.DecimalField(help_text="Length of one, in metres.", **_METRES)
    width_m = models.DecimalField(help_text="Width of one, in metres.", **_METRES)
    divisions = models.ManyToManyField(
        "core.ReqTeamEstimate",
        blank=True,
        related_name="areas",
        help_text="Whose teams compete here. None ticked: every team of the league.",
    )
    #: On the top level only: the day by which every league's list is due. A league can still
    #: change its list after it.
    due_on = models.DateField(null=True, blank=True)
    #: On a league: when its list was marked complete, and who marked it. The mark stays when
    #: the list changes; "Reopen" takes it away.
    complete_at = models.DateTimeField(null=True, blank=True)
    complete_by = _by()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament"], condition=Q(parent__isnull=True), name="reqnode_one_root"
            ),
            models.UniqueConstraint(fields=["parent", "name"], name="reqnode_unique_name"),
        ]

    def __str__(self):
        return self.name

    @property
    def is_area(self) -> bool:
        return self.kind == self.Kind.AREA

    @property
    def editor_kind(self) -> str:
        """Whose list this level or league holds: a level's is the local organizing committee's
        (LOC), a league's its committee's."""
        return "LOC" if self.kind == self.Kind.LEVEL else "League"

    @property
    def editor_title(self) -> str:
        """What an editor of this level or league is called."""
        return f"{self.editor_kind} Requirements Editor"

    def clean(self):
        if self.count is not None and self.count_min is not None and self.count_min > self.count:
            raise ValidationError(
                {"count_min": "The fewest that work cannot be more than how many."}
            )
        parent, kind, kinds = self.parent, self.kind, self.Kind
        if parent is None:
            if kind != kinds.LEVEL:
                raise ValidationError("The top of the tree is a level.")
            return
        allowed = {
            kinds.LEVEL: (kinds.LEVEL,),
            kinds.LEAGUE: (kinds.LEVEL,),
            kinds.AREA: (kinds.LEAGUE, kinds.AREA),
        }[kind]
        if parent.kind not in allowed:
            raise ValidationError(
                f"A {self.get_kind_display().lower()} cannot sit below "
                f"a {parent.get_kind_display().lower()}."
            )
        if kind == kinds.AREA and parent.is_area and parent.parent.is_area:
            raise ValidationError(
                "A competition area below another one cannot have areas of its own."
            )


class ReqTeamEstimate(models.Model):
    """How many teams a league expects, per division; the lines counted per team use it."""

    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="team_estimates")
    label = models.CharField(max_length=80, help_text="The division, or “All teams”.")
    registered_last_season = models.PositiveIntegerField(null=True, blank=True)
    teams_min = models.PositiveIntegerField(default=0)
    teams_expected = models.PositiveIntegerField(default=0)
    teams_max = models.PositiveIntegerField(default=0)
    members_per_team = models.DecimalField(
        max_digits=5, decimal_places=1, default=Decimal(0), validators=[MinValueValidator(0)]
    )
    position = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["node", "label"], name="reqteamestimate_unique_label"),
            models.CheckConstraint(
                condition=Q(members_per_team__gte=0), name="reqteamestimate_members_gte_0"
            ),
        ]

    def __str__(self):
        return self.label

    def clean(self):
        low, expected, high = self.teams_min, self.teams_expected, self.teams_max
        if None not in (low, expected, high) and not low <= expected <= high:
            raise ValidationError({"teams_expected": "Expected lies between at least and at most."})


class ReqItemType(models.Model):
    """A type of item (Furniture, Power, Network): the order list groups by it."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="req_item_types"
    )
    name = models.CharField(max_length=60)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tournament", "name"], name="reqitemtype_unique_name")
        ]

    def __str__(self):
        return self.name


class ReqItem(models.Model):
    """Something a line asks for. One name means the same thing in every league, unless it is
    ``league_specific`` (a goal, a ball, a prop): then the order list names it per league."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="req_items"
    )
    # RESTRICT, not PROTECT: deleting the tournament takes the type and its items together.
    type = models.ForeignKey(ReqItemType, on_delete=models.RESTRICT, related_name="items")
    name = models.CharField(max_length=120)
    league_specific = models.BooleanField(
        default=False,
        help_text="Tick it if every league means something different by it (a goal, a ball). "
        "A new line starts with this choice.",
    )
    is_active = models.BooleanField(
        default=True, help_text="Untick to keep it on old lines and offer it for no new one."
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["tournament", "name"], name="reqitem_unique_name")
        ]

    def __str__(self):
        return self.name


class ReqLine(models.Model):
    """One requirement: so many of an item, counted in some way, somewhere.

    ``reach`` says where it is counted: at its node, at every league below its node or at every
    competition area below it. A line of a competition area is counted at that area and at the
    areas below it. A line with a ``parent`` is a part of that line (the net of a goal): it is
    counted per one of the parent and goes where the parent goes.
    """

    class Reach(models.TextChoices):
        HERE = "here", "Needed once for the level or league"
        LEAGUES = "leagues", "For every league below"
        AREAS = "areas", "For every competition area below"

    class Place(models.TextChoices):
        OFFICE = "office", "League office"
        INSPECTION = "inspection", "Inspection"
        ROOMS = "rooms", "Rooms"
        TEAM_AREA = "team_area", "Team area"
        PUBLIC = "public", "Public area"
        GENERAL = "general", "General"
        AREA = "area", "Competition area"

    class Basis(models.TextChoices):
        FIXED = "fixed", "in total"
        AREA = "area", "per competition area"
        TEAM = "team", "per team"
        MEMBER = "member", "per team member"
        DAY = "day", "per day"
        PARENT = "parent", "per one of the line it is a part of"

    class Unit(models.TextChoices):
        PIECES = "pcs", "pieces"
        METRES = "m", "metres"
        SQUARE_METRES = "m2", "square metres"

    class Provider(models.TextChoices):
        ORGANIZERS = "loc", "The organizers provide it"
        LEAGUE = "league", "The league brings it"

    class Priority(models.TextChoices):
        MUST = "must", "Must have"
        SHOULD = "should", "Should have"
        NICE = "nice", "Nice to have"

    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="lines")
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="parts"
    )
    reach = models.CharField(max_length=10, choices=Reach.choices, default=Reach.HERE)
    place = models.CharField(max_length=12, choices=Place.choices, default=Place.GENERAL)
    item = models.ForeignKey(ReqItem, on_delete=models.RESTRICT, related_name="lines")
    specification = models.CharField(max_length=300, blank=True)
    quantity = models.DecimalField(default=Decimal(1), **_QUANTITY)
    basis = models.CharField(max_length=10, choices=Basis.choices, default=Basis.FIXED)
    per_n = models.PositiveIntegerField(
        default=1, help_text="2 here with “per team” means one for every 2 teams."
    )
    spare = models.DecimalField(
        default=Decimal(0), help_text="Added once wherever the line is counted.", **_QUANTITY
    )
    unit = models.CharField(max_length=4, choices=Unit.choices, default=Unit.PIECES)
    provider = models.CharField(
        max_length=10, choices=Provider.choices, default=Provider.ORGANIZERS
    )
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MUST)
    league_specific = models.BooleanField(
        default=False,
        help_text="Ticked: the order list names it for this league alone (“HSL goal”). "
        "Unticked: it is summed with the same item of other leagues.",
    )
    position = models.PositiveIntegerField(default=0)
    created_by = _by()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gte=0), name="reqline_quantity_gte_0"),
            models.CheckConstraint(condition=Q(spare__gte=0), name="reqline_spare_gte_0"),
            models.CheckConstraint(condition=Q(per_n__gte=1), name="reqline_per_n_gte_1"),
            models.CheckConstraint(
                condition=Q(parent__isnull=False, basis="parent")
                | (Q(parent__isnull=True) & ~Q(basis="parent")),
                name="reqline_part_is_counted_per_parent",
            ),
        ]

    def __str__(self):
        return f"{self.item} ({self.specification})" if self.specification else str(self.item)

    def counting_of(self, quantity) -> str:
        """How ``quantity`` of it is counted, in words: ``2 per team, 1 spare``; a part names
        its line's item, ``3 per Table``."""
        of = self.parent.item.name if self.parent_id else ""
        return counting(quantity, self.basis, self.per_n, self.spare, self.unit, of)

    @property
    def counting(self) -> str:
        return self.counting_of(self.quantity)

    @property
    def reach_label(self) -> str:
        """Where it is counted, with the name of its level or league: the headings' words."""
        if self.reach == self.Reach.HERE:
            return f"Needed once for {self.node.name}"
        return self.get_reach_display()

    @classmethod
    def reaches_for(cls, kind: str) -> tuple[str, ...]:
        """The reaches a line on a node of ``kind`` can have."""
        kinds, reach = ReqNode.Kind, cls.Reach
        return {
            kinds.LEVEL: (reach.HERE, reach.LEAGUES, reach.AREAS),
            kinds.LEAGUE: (reach.HERE, reach.AREAS),
            kinds.AREA: (reach.HERE,),
        }[kind]

    def clean(self):
        if not self.node_id:
            return
        if self.parent_id:
            parent = self.parent
            if parent.node_id != self.node_id or parent.parent_id:
                raise ValidationError("A part belongs to a line of the same list.")
            self.reach, self.place, self.basis = parent.reach, parent.place, self.Basis.PARENT
            return
        if self.basis == self.Basis.PARENT:
            raise ValidationError({"basis": "Only a part is counted per one of its line."})
        if self.reach not in self.reaches_for(self.node.kind):
            raise ValidationError({"reach": "A line here cannot reach that far."})
        at_areas = self.node.is_area or self.reach == self.Reach.AREAS
        if at_areas:
            self.place = self.Place.AREA
        elif self.place == self.Place.AREA:
            raise ValidationError({"place": "Pick where it is needed."})


class ReqDifference(models.Model):
    """Where a node differs from a line that reaches it: another number, or not needed.

    It applies to ``node`` and everything below it that the line reaches. ``field_no`` narrows
    it to one single competition area of ``node`` (the 2nd of 4); 0 means all of them.
    """

    line = models.ForeignKey(ReqLine, on_delete=models.CASCADE, related_name="differences")
    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="differences")
    field_no = models.PositiveSmallIntegerField(default=0)
    quantity = models.DecimalField(null=True, blank=True, **_QUANTITY)
    not_needed = models.BooleanField(default=False)
    updated_by = _by()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["line", "node", "field_no"]
        constraints = [
            models.UniqueConstraint(
                fields=["line", "node", "field_no"], name="reqdifference_unique_target"
            ),
            models.CheckConstraint(
                condition=Q(quantity__isnull=True) | Q(quantity__gte=0),
                name="reqdifference_quantity_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(not_needed=True, quantity__isnull=True)
                | Q(not_needed=False, quantity__isnull=False),
                name="reqdifference_number_or_not_needed",
            ),
        ]

    def __str__(self):
        where = f"{self.node} no. {self.field_no}" if self.field_no else str(self.node)
        return f"{self.line} at {where}"

    def clean(self):
        if self.not_needed == (self.quantity is not None):
            raise ValidationError("Give a number or say it is not needed, not both.")


class ReqEditor(models.Model):
    """An account that edits a node and everything below it. Entered by hand (#858)."""

    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="editors")
    user = models.ForeignKey(_USER, on_delete=models.CASCADE, related_name="req_editor_of")
    added_by = _by()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["node", "id"]
        constraints = [
            models.UniqueConstraint(fields=["node", "user"], name="reqeditor_unique_user")
        ]

    def __str__(self):
        return f"{self.user} for {self.node}"


class ReqOrderStatus(models.Model):
    """How far the organizers are with one row of the order list: acquired, set up.

    A row is an item of one size or kind in a unit; ``node`` is set for a league-specific row
    (whose it is). A tick keeps the total it was given for, so the list can say when the row
    has grown since.
    """

    item = models.ForeignKey(ReqItem, on_delete=models.CASCADE, related_name="order_statuses")
    unit = models.CharField(max_length=4, choices=ReqLine.Unit.choices, default=ReqLine.Unit.PIECES)
    # Three times a specification: comparing without case can make a letter three letters.
    kind = models.CharField(
        max_length=900,
        blank=True,
        help_text="The size or kind of the row, as rows are told apart (core.locreq.order.kind).",
    )
    node = models.ForeignKey(
        ReqNode, on_delete=models.CASCADE, null=True, blank=True, related_name="order_statuses"
    )
    acquired_at = models.DateTimeField(null=True, blank=True)
    acquired_by = _by()
    acquired_total = models.DecimalField(**_TOTAL)
    set_up_at = models.DateTimeField(null=True, blank=True)
    set_up_by = _by()
    set_up_total = models.DecimalField(**_TOTAL)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["item", "unit", "kind", "node"]
        constraints = [
            models.UniqueConstraint(
                fields=["item", "unit", "kind"],
                condition=Q(node__isnull=True),
                name="reqorderstatus_unique_shared_row",
            ),
            models.UniqueConstraint(
                fields=["item", "unit", "kind", "node"], name="reqorderstatus_unique_league_row"
            ),
        ]

    def __str__(self):
        return f"{self.node}: {self.item}" if self.node_id else str(self.item)


class ReqSnapshot(models.Model):
    """A node's list as it stood at one moment, kept to read: last year's list a new list
    starts from, and later the list at the deadline."""

    class Kind(models.TextChoices):
        LAST_YEAR = "last_year", "Last year's list"
        DEADLINE = "deadline", "List at the deadline"

    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="snapshots")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    label = models.CharField(max_length=80)
    data = models.JSONField(default=dict)
    taken_by = _by()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["node", "-created_at", "-id"]

    def __str__(self):
        return f"{self.node}: {self.label}"


# --- Later steps of #858 -----------------------------------------------------------------------


class ReqNote(models.Model):
    """A comment on a node or one of its lines, or the notice an edit leaves for the other
    side until someone there has seen it."""

    class Kind(models.TextChoices):
        COMMENT = "comment", "Comment"
        CHANGE = "change", "Change"

    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="notes")
    line = models.ForeignKey(
        ReqLine, on_delete=models.SET_NULL, null=True, blank=True, related_name="notes"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.COMMENT)
    body = models.TextField()
    author = _by()
    created_at = models.DateTimeField(auto_now_add=True)
    seen_at = models.DateTimeField(null=True, blank=True)
    seen_by = _by()

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.get_kind_display()} on {self.node}"


class ReqChangeset(models.Model):
    """Suggested changes that belong together, with one comment. They apply when everyone
    asked has said yes (``ReqChangesetAnswer``)."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        APPLIED = "applied", "Applied"
        DECLINED = "declined", "Declined"
        WITHDRAWN = "withdrawn", "Withdrawn"
        DUPLICATE = "duplicate", "Duplicate"

    class Source(models.TextChoices):
        PERSON = "person", "Someone suggested it"
        DRAWING = "drawing", "Read from a drawing"

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="req_changesets"
    )
    author = _by()
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.PERSON)
    comment = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    duplicate_of = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="duplicates"
    )
    changes = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Suggestion {self.pk}"


class ReqChangesetAnswer(models.Model):
    """One side whose yes a changeset needs: a league, or the organizers (no ``node``)."""

    class Answer(models.TextChoices):
        YES = "yes", "Yes"
        NO = "no", "No"

    changeset = models.ForeignKey(ReqChangeset, on_delete=models.CASCADE, related_name="answers")
    node = models.ForeignKey(
        ReqNode, on_delete=models.CASCADE, null=True, blank=True, related_name="changeset_answers"
    )
    answer = models.CharField(max_length=3, choices=Answer.choices, blank=True)
    answered_by = _by()
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["changeset", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["changeset"],
                condition=Q(node__isnull=True),
                name="reqchangesetanswer_one_for_organizers",
            ),
            models.UniqueConstraint(
                fields=["changeset", "node"], name="reqchangesetanswer_one_per_node"
            ),
        ]

    def __str__(self):
        return f"{self.node or 'Organizers'} on {self.changeset}"


class ReqShareGroup(models.Model):
    """Leagues that share an item: together they order ``quantity`` instead of the sum of
    their lines, once every member has signed."""

    item = models.ForeignKey(ReqItem, on_delete=models.CASCADE, related_name="share_groups")
    unit = models.CharField(max_length=4, choices=ReqLine.Unit.choices, default=ReqLine.Unit.PIECES)
    quantity = models.DecimalField(**_QUANTITY)
    note = models.CharField(max_length=300, blank=True)
    created_by = _by()
    created_at = models.DateTimeField(auto_now_add=True)
    dropped_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["item", "id"]

    def __str__(self):
        return f"Shared {self.item}"


class ReqShareMember(models.Model):
    """A league in a share group, and who signed for it."""

    group = models.ForeignKey(ReqShareGroup, on_delete=models.CASCADE, related_name="members")
    node = models.ForeignKey(ReqNode, on_delete=models.CASCADE, related_name="share_memberships")
    signed_by = _by()
    signed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["group", "id"]
        constraints = [
            models.UniqueConstraint(fields=["group", "node"], name="reqsharemember_unique_node")
        ]

    def __str__(self):
        return f"{self.node} in {self.group}"


class ReqHall(models.Model):
    """A hall of the venue on the floor plan. The organizers switch a hall off when it is not
    used."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="req_halls"
    )
    name = models.CharField(max_length=80)
    is_open = models.BooleanField(default=True)
    note = models.CharField(max_length=300, blank=True)
    position = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tournament", "name"], name="reqhall_unique_name")
        ]

    def __str__(self):
        return self.name


class ReqPlacement(models.Model):
    """Something drawn in a hall: a competition area, or a thing that belongs to one (a
    ``parent``) and moves with it until it is moved on its own (``detached``)."""

    hall = models.ForeignKey(ReqHall, on_delete=models.CASCADE, related_name="placements")
    node = models.ForeignKey(
        ReqNode, on_delete=models.SET_NULL, null=True, blank=True, related_name="placements"
    )
    field_no = models.PositiveSmallIntegerField(default=0)
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="children"
    )
    label = models.CharField(max_length=120)
    x_m = models.DecimalField(max_digits=9, decimal_places=2)
    y_m = models.DecimalField(max_digits=9, decimal_places=2)
    rotation = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal(0))
    length_m = models.DecimalField(**_METRES)
    width_m = models.DecimalField(**_METRES)
    detached = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["hall", "id"]

    def __str__(self):
        return self.label
