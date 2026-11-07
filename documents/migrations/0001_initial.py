"""State-only move of the documents models out of ``rescue`` (their tables keep the
``rescue_*`` names until ``0002_table_names``)."""

import django.core.validators
import django.db.models.deletion
import documents.models
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("core", "0065_qualify_override"),
        ("rescue", "0017_rename_document_models"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.CreateModel(
                    name="CabinetFile",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("sport", models.CharField(blank=True, default="", max_length=16)),
                        ("file", models.FileField(upload_to=documents.models.cabinet_file_path)),
                        ("original_name", models.CharField(max_length=255)),
                        ("content_type", models.CharField(blank=True, default="", max_length=100)),
                        ("size", models.PositiveBigIntegerField(default=0)),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        (
                            "league",
                            models.ForeignKey(
                                blank=True,
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="cabinet_files",
                                to="core.league",
                            ),
                        ),
                        (
                            "team",
                            models.ForeignKey(
                                blank=True,
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="cabinet_files",
                                to="core.team",
                            ),
                        ),
                        (
                            "tournament",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="cabinet_files",
                                to="core.tournament",
                            ),
                        ),
                        (
                            "uploaded_by",
                            models.ForeignKey(
                                blank=True,
                                null=True,
                                on_delete=django.db.models.deletion.SET_NULL,
                                related_name="+",
                                to=settings.AUTH_USER_MODEL,
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_cabinetfile",
                        "ordering": ["-created_at"],
                    },
                ),
                migrations.CreateModel(
                    name="Document",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("sport", models.CharField(blank=True, default="", max_length=16)),
                        (
                            "kind",
                            models.CharField(
                                choices=[
                                    ("document", "Document (Rescue)"),
                                    ("item", "Hand-in item"),
                                ],
                                default="document",
                                max_length=16,
                            ),
                        ),
                        ("name", models.CharField(blank=True, default="", max_length=120)),
                        ("description", models.TextField(blank=True, default="")),
                        ("template_key", models.CharField(blank=True, default="", max_length=32)),
                        ("shared_key", models.UUIDField(blank=True, null=True)),
                        ("enabled", models.BooleanField(default=False)),
                        (
                            "requirement",
                            models.CharField(
                                choices=[
                                    ("required", "Required"),
                                    ("optional", "Optional"),
                                    ("off", "Off"),
                                ],
                                default="optional",
                                max_length=10,
                            ),
                        ),
                        (
                            "hand_in",
                            models.CharField(
                                choices=[
                                    ("file", "File upload"),
                                    ("link", "Link"),
                                    ("form", "Online form"),
                                ],
                                default="form",
                                max_length=8,
                            ),
                        ),
                        ("file_formats", models.JSONField(blank=True, default=list)),
                        ("max_file_mb", models.PositiveIntegerField(blank=True, null=True)),
                        ("default_deadline", models.DateTimeField(blank=True, null=True)),
                        ("deadline_zone", models.CharField(blank=True, default="", max_length=64)),
                        (
                            "late_policy",
                            models.CharField(
                                choices=[
                                    ("closed", "Closed at the deadline"),
                                    ("accept_late", "Accept late, marked late"),
                                ],
                                default="closed",
                                max_length=12,
                            ),
                        ),
                        (
                            "late_penalty_percent",
                            models.PositiveSmallIntegerField(
                                default=0,
                                validators=[django.core.validators.MaxValueValidator(100)],
                            ),
                        ),
                        ("counts_toward_ranking", models.BooleanField(default=False)),
                        (
                            "ranking_points",
                            models.DecimalField(
                                blank=True, decimal_places=2, max_digits=6, null=True
                            ),
                        ),
                        (
                            "score_mode",
                            models.CharField(
                                choices=[
                                    ("normalized", "Normalized against the league's best"),
                                    ("absolute", "Absolute points"),
                                ],
                                default="normalized",
                                max_length=10,
                            ),
                        ),
                        ("scoring", models.JSONField(blank=True, default=dict)),
                        ("order", models.PositiveIntegerField(default=0)),
                        ("max_length", models.PositiveIntegerField(blank=True, null=True)),
                        ("blocks", models.JSONField(default=list)),
                        (
                            "league",
                            models.ForeignKey(
                                blank=True,
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="documents",
                                to="core.league",
                            ),
                        ),
                        (
                            "linked_files",
                            models.ManyToManyField(
                                blank=True,
                                related_name="linked_by_items",
                                to="documents.cabinetfile",
                            ),
                        ),
                        (
                            "tournament",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="documents",
                                to="core.tournament",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_document",
                        "ordering": ["order", "id"],
                    },
                ),
                migrations.CreateModel(
                    name="MaterialsSeeded",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        (
                            "league",
                            models.OneToOneField(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="materials_seeded",
                                to="core.league",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_materialsseeded",
                    },
                ),
                migrations.CreateModel(
                    name="ReviewBlock",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("client_key", models.CharField(max_length=64)),
                        ("title", models.CharField(max_length=200)),
                        (
                            "weight",
                            models.DecimalField(
                                decimal_places=2,
                                default=1,
                                help_text="0 excludes this block from scoring entirely.",
                                max_digits=6,
                            ),
                        ),
                        ("order", models.PositiveIntegerField(default=0)),
                        (
                            "document",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="review_blocks",
                                to="documents.document",
                            ),
                        ),
                        (
                            "league",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="review_blocks",
                                to="core.league",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_reviewblock",
                        "ordering": ["order", "id"],
                    },
                ),
                migrations.CreateModel(
                    name="Reviewer",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("granted_at", models.DateTimeField(auto_now_add=True)),
                        ("via_grant", models.BooleanField(default=False)),
                        (
                            "league",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="reviewers",
                                to="core.league",
                            ),
                        ),
                        (
                            "user",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="reviewer_grants",
                                to=settings.AUTH_USER_MODEL,
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_reviewer",
                    },
                ),
                migrations.CreateModel(
                    name="ReviewAssignment",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("conflict_confirmed", models.BooleanField(default=False)),
                        (
                            "team",
                            models.ForeignKey(
                                blank=True,
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="+",
                                to="core.team",
                            ),
                        ),
                        (
                            "review_block",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="assignments",
                                to="documents.reviewblock",
                            ),
                        ),
                        (
                            "reviewer",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="block_assignments",
                                to="documents.reviewer",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_reviewassignment",
                    },
                ),
                migrations.CreateModel(
                    name="ReviewQuestion",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("client_key", models.CharField(max_length=64)),
                        ("title", models.CharField(max_length=300)),
                        ("description", models.TextField(blank=True, default="")),
                        ("scale_least", models.IntegerField(default=1)),
                        ("scale_most", models.IntegerField(default=6)),
                        ("required", models.BooleanField(default=True)),
                        ("levels", models.JSONField(blank=True, null=True)),
                        ("bonus", models.BooleanField(default=False)),
                        ("order", models.PositiveIntegerField(default=0)),
                        (
                            "review_block",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="questions",
                                to="documents.reviewblock",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_reviewquestion",
                        "ordering": ["order", "id"],
                    },
                ),
                migrations.CreateModel(
                    name="Submission",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("enabled", models.BooleanField(default=True)),
                        ("public", models.BooleanField(default=False)),
                        ("deadline", models.DateTimeField(blank=True, null=True)),
                        (
                            "penalty_percent",
                            models.PositiveSmallIntegerField(
                                default=0,
                                validators=[django.core.validators.MaxValueValidator(100)],
                            ),
                        ),
                        ("answers", models.JSONField(default=dict)),
                        ("submitted_at", models.DateTimeField(blank=True, null=True)),
                        ("late", models.BooleanField(default=False)),
                        (
                            "document",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="submissions",
                                to="documents.document",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_submission",
                    },
                ),
                migrations.CreateModel(
                    name="Review",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("scores", models.JSONField(default=dict)),
                        ("submitted_at", models.DateTimeField(blank=True, null=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                        (
                            "reviewer",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="reviews",
                                to=settings.AUTH_USER_MODEL,
                            ),
                        ),
                        (
                            "submission",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="reviews",
                                to="documents.submission",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_review",
                    },
                ),
                migrations.CreateModel(
                    name="SubmissionFile",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("question_id", models.CharField(max_length=64)),
                        (
                            "file",
                            models.FileField(upload_to=documents.models.rescue_document_file_path),
                        ),
                        ("original_name", models.CharField(max_length=255)),
                        ("uploaded_at", models.DateTimeField(auto_now=True)),
                        (
                            "submission",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="files",
                                to="documents.submission",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_submissionfile",
                    },
                ),
                migrations.CreateModel(
                    name="SubmissionImage",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("question_id", models.CharField(max_length=64)),
                        (
                            "file",
                            models.ImageField(
                                upload_to=documents.models.rescue_document_answer_image_path
                            ),
                        ),
                        (
                            "access_key",
                            models.CharField(
                                default=documents.models._generate_answer_image_key,
                                editable=False,
                                max_length=43,
                                unique=True,
                            ),
                        ),
                        ("uploaded_at", models.DateTimeField(auto_now_add=True)),
                        (
                            "submission",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="answer_images",
                                to="documents.submission",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_submissionimage",
                    },
                ),
                migrations.CreateModel(
                    name="SubmissionVersion",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("saved_at", models.DateTimeField()),
                        ("late", models.BooleanField(default=False)),
                        ("answers", models.JSONField(default=dict)),
                        ("files", models.JSONField(default=list)),
                        (
                            "saved_by",
                            models.ForeignKey(
                                blank=True,
                                null=True,
                                on_delete=django.db.models.deletion.SET_NULL,
                                related_name="+",
                                to=settings.AUTH_USER_MODEL,
                            ),
                        ),
                        (
                            "submission",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="versions",
                                to="documents.submission",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_submissionversion",
                        "ordering": ["-saved_at", "-pk"],
                    },
                ),
                migrations.CreateModel(
                    name="Survey",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("name", models.CharField(max_length=200)),
                        ("top_description", models.TextField(blank=True, default="")),
                        ("enabled", models.BooleanField(default=False)),
                        ("opens_at", models.DateTimeField()),
                        ("deadline", models.DateTimeField()),
                        ("allow_reedit", models.BooleanField(default=False)),
                        ("questions", models.JSONField(default=list)),
                        (
                            "leagues",
                            models.ManyToManyField(
                                blank=True, related_name="targeted_surveys", to="core.league"
                            ),
                        ),
                        (
                            "teams",
                            models.ManyToManyField(
                                blank=True, related_name="targeted_surveys", to="core.team"
                            ),
                        ),
                        (
                            "tournament",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="surveys",
                                to="core.tournament",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_survey",
                    },
                ),
                migrations.CreateModel(
                    name="SurveyAnswer",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("fixed", models.BooleanField(default=False)),
                        ("answers", models.JSONField(default=dict)),
                        ("submitted_at", models.DateTimeField(blank=True, null=True)),
                        (
                            "survey",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="answers",
                                to="documents.survey",
                            ),
                        ),
                        (
                            "team",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="survey_answers",
                                to="core.team",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_surveyanswer",
                    },
                ),
                migrations.CreateModel(
                    name="SurveyFileAnswer",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("question_id", models.CharField(max_length=64)),
                        (
                            "file",
                            models.FileField(upload_to=documents.models.survey_answer_file_path),
                        ),
                        ("original_name", models.CharField(max_length=255)),
                        ("uploaded_at", models.DateTimeField(auto_now=True)),
                        (
                            "answer",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="files",
                                to="documents.surveyanswer",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_surveyfileanswer",
                    },
                ),
                migrations.CreateModel(
                    name="TeamPortal",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        (
                            "access_token",
                            models.CharField(
                                db_index=True,
                                default=documents.models._generate_access_token,
                                max_length=43,
                                unique=True,
                            ),
                        ),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        (
                            "team",
                            models.OneToOneField(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="portal",
                                to="core.team",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "rescue_teamportal",
                    },
                ),
                migrations.AddField(
                    model_name="submission",
                    name="portal",
                    field=models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="submissions",
                        to="documents.teamportal",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="cabinetfile",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("league__isnull", False), ("sport", ""), ("team__isnull", True)
                            ),
                            models.Q(
                                ("league__isnull", True), ("sport", ""), ("team__isnull", False)
                            ),
                            models.Q(("league__isnull", True), ("team__isnull", True)),
                            _connector="OR",
                        ),
                        name="cabinetfile_one_folder",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="document",
                    constraint=models.UniqueConstraint(
                        condition=models.Q(("kind", "document")),
                        fields=("league", "kind"),
                        name="rescuedocumentconfig_one_document",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="document",
                    constraint=models.UniqueConstraint(
                        fields=("league", "name"), name="rescuedocumentconfig_name"
                    ),
                ),
                migrations.AddConstraint(
                    model_name="reviewblock",
                    constraint=models.UniqueConstraint(
                        fields=("document", "client_key"), name="rescuereviewblock_one_per_key"
                    ),
                ),
                migrations.AddConstraint(
                    model_name="reviewer",
                    constraint=models.UniqueConstraint(
                        fields=("user", "league"), name="rescuedocumentreviewer_one_per_league"
                    ),
                ),
                migrations.AddConstraint(
                    model_name="reviewassignment",
                    constraint=models.UniqueConstraint(
                        condition=models.Q(("team__isnull", False)),
                        fields=("review_block", "reviewer", "team"),
                        name="rescuereviewassignment_one_per_reviewer_block_team",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="reviewassignment",
                    constraint=models.UniqueConstraint(
                        condition=models.Q(("team__isnull", True)),
                        fields=("review_block", "reviewer"),
                        name="rescuereviewassignment_one_per_reviewer_block_all_teams",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="reviewquestion",
                    constraint=models.UniqueConstraint(
                        fields=("review_block", "client_key"),
                        name="rescuereviewquestion_one_per_key",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="review",
                    constraint=models.UniqueConstraint(
                        fields=("submission", "reviewer"),
                        name="rescuedocumentreview_one_per_reviewer",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="submissionfile",
                    constraint=models.UniqueConstraint(
                        fields=("submission", "question_id"),
                        name="rescuedocumentfile_one_per_question",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="surveyanswer",
                    constraint=models.UniqueConstraint(
                        fields=("survey", "team"), name="surveyanswer_one_per_team"
                    ),
                ),
                migrations.AddConstraint(
                    model_name="surveyfileanswer",
                    constraint=models.UniqueConstraint(
                        fields=("answer", "question_id"), name="surveyfileanswer_one_per_question"
                    ),
                ),
                migrations.AddConstraint(
                    model_name="submission",
                    constraint=models.UniqueConstraint(
                        fields=("portal", "document"), name="rescueteamdocument_one_per_config"
                    ),
                ),
            ],
        ),
    ]
