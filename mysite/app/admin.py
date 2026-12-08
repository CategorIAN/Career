from typing import Any
from django.contrib import admin
from .models import (Company, Role, RoleTask, Address, City,
                     State, Country, County, School, Education,
                     Project, ProjectTask, Skill, Course, Supervisor, Reference,
                     Residency, ProfileSetting, SearchObservation, SearchPath,
                     JobPosting, Application, Professional, Recruiter, InterviewPracticeSession,
                     InterviewPracticeMessage, ChecklistItem, ProjectChecklist,
                     ProjectActionItem, TogglTimeEntry, TogglSyncStatus)


class RoleTaskInline(admin.TabularInline):
    model = RoleTask
    extra = 1


@admin.register(Country)
class CountryAdmin(admin.ModelAdmin):
    list_display = ("name", "code")
    search_fields = ("name", "code")


@admin.register(State)
class StateAdmin(admin.ModelAdmin):
    list_display = ("name", "abbreviation", "country")
    search_fields = ("name", "abbreviation", "country__name")


@admin.register(County)
class CountyAdmin(admin.ModelAdmin):
    list_display = ("name", "state")
    search_fields = ("name", "state__name", "state__abbreviation")


@admin.register(City)
class CityAdmin(admin.ModelAdmin):
    list_display = ("name", "state", "population")
    search_fields = ("name", "state__name", "state__abbreviation")


class CourseInline(admin.TabularInline):
    model = Course
    extra = 1
    ordering = ("sort_order",)
    filter_horizontal = ("skills",)


class SupervisorInline(admin.TabularInline):
    model = Supervisor
    extra = 1


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "company",
        "start_date",
        "end_date",
        "current",
        "short_term",
        "starting_pay",
        "ending_pay",
        "pay_frequency",
        "is_public",
    )
    list_filter = ("current", "short_term", "is_public", "company")
    search_fields = ("title", "company__name", "description")
    filter_horizontal = ("skills",)
    inlines = [RoleTaskInline, SupervisorInline]

    def formfield_for_foreignkey(
        self,
        db_field: Any,
        request: Any,
        **kwargs: Any,
    ) -> Any:
        """Return the Role company selector with companies in alphabetical order."""
        if db_field.name == "company":
            kwargs["queryset"] = Company.objects.order_by("name", "pk")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ProfessionalCompanyInline(admin.TabularInline):
    model = Professional.companies.through
    extra = 1
    verbose_name = "Professional"
    verbose_name_plural = "Professionals"


class RecruiterCompanyInline(admin.TabularInline):
    model = Recruiter.companies.through
    extra = 1
    verbose_name = "Recruiter"
    verbose_name_plural = "Recruiters"


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "website", "address")
    search_fields = ("name", "description")

    inlines = [
        ProfessionalCompanyInline,
        RecruiterCompanyInline,
    ]


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = ("street_1", "city", "postal_code")
    search_fields = ("street_1", "street_2", "postal_code")


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = ("name", "website")
    search_fields = ("name",)


@admin.register(Education)
class EducationAdmin(admin.ModelAdmin):
    list_display = ("degree", "field_of_study", "school", "start_date", "end_date", "graduated")
    list_filter = ("graduated", "school")
    search_fields = ("degree", "field_of_study", "school__name", "description")
    inlines = [CourseInline]


class ProjectTaskInline(admin.TabularInline):
    model = ProjectTask
    extra = 1


class ProjectChecklistInline(admin.TabularInline):
    model = ProjectChecklist
    extra = 0


class ProjectActionItemInline(admin.TabularInline):
    model = ProjectActionItem
    extra = 0


@admin.register(Skill)
class SkillAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("title", "resume_ready", "is_public", "start_date", "end_date", "sort_order")
    list_filter = ("resume_ready", "is_public")
    search_fields = ("title", "short_description", "description")
    filter_horizontal = ("skills",)
    inlines = [ProjectTaskInline, ProjectChecklistInline, ProjectActionItemInline]


@admin.register(ChecklistItem)
class ChecklistItemAdmin(admin.ModelAdmin):
    list_display = ("name", "review_interval_days")
    ordering = ("id",)


@admin.register(ProjectActionItem)
class ProjectActionItemAdmin(admin.ModelAdmin):
    list_display = ("project", "short_description", "completed_at", "sort_order")
    list_filter = ("completed_at", "project")

    @staticmethod
    def short_description(obj: Any) -> Any:
        """Executes this callable."""
        return obj.description[:80]


@admin.register(TogglTimeEntry)
class TogglTimeEntryAdmin(admin.ModelAdmin):
    list_display = ("external_id", "project", "source_project_name", "started_at", "duration_seconds", "is_running", "is_ambiguous", "is_deleted_at_source")
    list_filter = ("is_running", "is_ambiguous", "is_deleted_at_source", "project")
    search_fields = ("external_id", "description", "source_project_name")
    readonly_fields = ("imported_at", "updated_at")


@admin.register(TogglSyncStatus)
class TogglSyncStatusAdmin(admin.ModelAdmin):
    list_display = ("last_successful_sync_at", "coverage_start_date", "coverage_end_date")


@admin.register(ProjectTask)
class ProjectTaskAdmin(admin.ModelAdmin):
    list_display = ("project", "short_description", "resume_ready", "sort_order")
    list_filter = ("resume_ready", "project")
    search_fields = ("description", "project__title")

    @staticmethod
    def short_description(obj: Any) -> Any:
        """Executes this callable."""
        return obj.description[:80]


@admin.register(Reference)
class ReferenceAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "role__title",
        "education",
        "relationship",
        "preferred",
        "may_contact",
    )

    list_filter = (
        "preferred",
        "may_contact",
        "role__company",
        "education__school",
    )

    search_fields = (
        "name",
        "title",
        "relationship",
        "email",
        "notes",
        "role__title",
        "role__company__name",
        "education__school__name",
    )

    ordering = (
        "name",
    )

    autocomplete_fields = (
        "role",
        "education",
    )


@admin.register(Residency)
class ResidencyAdmin(admin.ModelAdmin):
    list_display = (
        "address",
        "start_date",
        "end_date",
        "current",
    )

    list_filter = (
        "current",
        "address__city",
    )

    search_fields = (
        "address__street_1",
        "address__street_2",
        "address__city__name",
        "address__postal_code",
        "notes",
    )

    ordering = (
        "-start_date",
    )

    autocomplete_fields = (
        "address",
    )


@admin.register(ProfileSetting)
class ProfileSettingAdmin(admin.ModelAdmin):
    list_display = ("key", "short_value")
    search_fields = ("key", "value", "notes")

    @admin.display(description="Value")
    def short_value(self, obj: Any) -> Any:
        """Executes this callable."""
        return obj.value[:80] + "..." if len(obj.value) > 80 else obj.value


@admin.register(SearchObservation)
class SearchObservationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "search_path",
        "job_posting",
        "complete",
        "success",
        "created",
    )

    list_filter = (
        "complete",
        "created",
    )

    search_fields = (
        "search_path__search_term__term",
        "search_path__company__name",
        "search_path__platform__name",
        "job_posting__title",
        "job_posting__company_name",
    )

    readonly_fields = (
        "created",
        "success",
    )

    list_select_related = (
        "search_path",
        "search_path__company",
        "search_path__platform",
        "search_path__search_term",
        "job_posting",
    )

    ordering = ("-created",)


@admin.register(SearchPath)
class SearchPathAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "source",
        "search_term",
        "source_type",
        "active",
        "observation_count",
        "success_count",
        "success_probability_display",
        "alpha_display",
    )

    list_filter = (
        "active",
        "platform",
        "company",
        "search_term",
    )

    search_fields = (
        "platform__name",
        "company__name",
        "search_term__term",
    )

    list_select_related = (
        "platform",
        "company",
        "search_term",
    )

    ordering = ("id",)

    @admin.display(description="Source")
    def source(self, obj: Any) -> Any:
        """Executes this callable."""
        return obj.platform or obj.company

    @admin.display(description="Success Probability")
    def success_probability_display(self, obj: Any) -> Any:
        """Executes this callable."""
        return f"{obj.success_probability:.1%}"

    @admin.display(description="Alpha")
    def alpha_display(self, obj: Any) -> Any:
        """Executes this callable."""
        return f"{obj.alpha:.2f}"


@admin.register(JobPosting)
class JobPostingAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "title",
        "company_name",
        "ai_recommend_apply",
        "apply_to",
        "created",
    )

    list_filter = (
        "ai_recommend_apply",
        "apply_to",
        "created",
    )

    search_fields = (
        "title",
        "company_name",
        "description",
    )

    readonly_fields = (
        "created",
    )

    ordering = ("-created",)


@admin.register(Application)
class ApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "job_posting",
        "company",
        "outcome",
        "stage",
        "submitted",
        "stop_reason",
        "created",
    )
    list_filter = ("outcome", "stage", "stop_reason")
    search_fields = ("job_posting__title", "job_posting__company_name", "company__name")
    list_select_related = ("job_posting", "company")
    readonly_fields = ("created",)
    ordering = ("-created", "-pk")


@admin.register(InterviewPracticeSession)
class InterviewPracticeSessionAdmin(admin.ModelAdmin):
    list_display = (
        "application",
        "interview_type",
        "created",
        "ended_at",
        "interview_email",
    )
    list_filter = ("interview_type", ("ended_at", admin.EmptyFieldListFilter))
    search_fields = (
        "application__job_posting__title",
        "application__job_posting__company_name",
        "interview_email__subject",
    )
    list_select_related = ("application__job_posting", "interview_email")
    readonly_fields = ("created", "context_snapshot", "feedback")
    ordering = ("-created", "-pk")


@admin.register(InterviewPracticeMessage)
class InterviewPracticeMessageAdmin(admin.ModelAdmin):
    list_display = ("session", "role", "created")
    list_filter = ("role", "created")
    search_fields = ("content", "session__application__job_posting__title")
    list_select_related = ("session__application__job_posting",)
    readonly_fields = ("created",)
    ordering = ("created", "pk")






