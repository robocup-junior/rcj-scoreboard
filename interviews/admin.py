from django.contrib import admin

from core.admin import FrozenOneToOneMixin
from interviews.models import (
    Interview,
    InterviewAssignment,
    InterviewScore,
    InterviewTemplate,
)


@admin.register(InterviewTemplate)
class InterviewTemplateAdmin(admin.ModelAdmin):
    list_display = ("name", "tournament", "audience", "source")
    list_filter = ("tournament",)
    list_select_related = ("tournament", "source")
    search_fields = ("name",)


@admin.register(Interview)
class InterviewAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "league"
    list_display = ("name", "league", "interviewers_per_team", "counts_toward_ranking")
    list_filter = ("league__tournament",)
    list_select_related = ("league__tournament",)


@admin.register(InterviewAssignment)
class InterviewAssignmentAdmin(admin.ModelAdmin):
    list_display = ("interview", "team", "interviewer", "conflict_confirmed")
    list_filter = ("interview__league__tournament",)
    list_select_related = ("interview__league", "team", "interviewer")


@admin.register(InterviewScore)
class InterviewScoreAdmin(admin.ModelAdmin):
    list_display = ("interview", "team", "interviewer", "submitted_at", "conflict_declared_at")
    list_filter = ("interview__league__tournament",)
    list_select_related = ("interview__league", "team", "interviewer")
