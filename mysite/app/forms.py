from typing import Any
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django import forms
from django.core.exceptions import ValidationError
from django.forms import inlineformset_factory, modelformset_factory
from django.utils import timezone
from django.utils.dateparse import parse_duration

from .models import (
    Application,
    ApplicationEmail,
    InterviewPracticeSession,
    Company,
    ChecklistItem,
    Course,
    Education,
    Feature,
    FeatureLink,
    JobPosting,
    Platform,
    PlatformFeature,
    PlatformSkill,
    Professional,
    Project,
    ProjectActionItem,
    ProjectChecklist,
    ProjectTask,
    Recruiter,
    Role,
    RoleTask,
    SearchPath,
    SearchTerm,
    Connect,
    Skill,
)


MOUNTAIN_TIME_ZONE = ZoneInfo("America/Denver")


class ContactForm(forms.Form):
    name = forms.CharField(max_length=200)
    email = forms.EmailField()
    subject = forms.CharField(max_length=200)
    message = forms.CharField(widget=forms.Textarea(attrs={"rows": 8}))
    website = forms.CharField(required=False, widget=forms.HiddenInput)


class CompanyForm(forms.ModelForm):
    class Meta:
        model = Company
        fields = [
            "name",
            "website",
            "linkedin_url",
            "email",
            "phone",
            "description",
            "job_search_enabled",
            "supports_job_search_terms",
        ]
        widgets = {
            "website": forms.URLInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "readonly": "readonly",
                }
            ),
            "linkedin_url": forms.URLInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "readonly": "readonly",
                }
            ),
            "email": forms.EmailInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "readonly": "readonly",
                }
            ),
            "phone": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "readonly": "readonly",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "rows": 3,
                    "style": "width: 20rem;",
                }
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)


class RoleCoreEditForm(forms.ModelForm):
    class Meta:
        model = Role
        fields = [
            "title",
            "company",
            "start_date",
            "end_date",
            "current",
            "short_term",
            "is_public",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
        }

    def clean(self) -> Any:
        """Validates the model state."""
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "End date cannot be before the start date.")
        return cleaned_data


class RoleDetailsEditForm(forms.ModelForm):
    class Meta:
        model = Role
        fields = [
            "description",
            "reason_for_leaving",
            "starting_pay",
            "ending_pay",
            "pay_frequency",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 5}),
        }


class RoleSkillsEditForm(forms.ModelForm):
    class Meta:
        model = Role
        fields = ["skills"]
        widgets = {
            "skills": forms.SelectMultiple(attrs={"size": 8}),
        }


class RoleTaskEditForm(forms.ModelForm):
    class Meta:
        model = RoleTask
        fields = ["description", "resume_ready"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


RoleTaskEditFormSet = inlineformset_factory(
    Role,
    RoleTask,
    form=RoleTaskEditForm,
    extra=0,
    can_delete=False,
    can_order=True,
)


class ProjectCoreEditForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = [
            "title",
            "start_date",
            "end_date",
            "resume_ready",
            "is_public",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
        }

    def clean(self) -> Any:
        """Validates the model state."""
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "End date cannot be before the start date.")
        return cleaned_data


class ProjectDetailsEditForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["short_description", "description", "github_url", "live_url"]
        widgets = {
            "short_description": forms.Textarea(attrs={"rows": 3}),
            "description": forms.Textarea(attrs={"rows": 6}),
        }


class ProjectSkillsEditForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["skills"]
        widgets = {
            "skills": forms.SelectMultiple(attrs={"size": 8}),
        }


class ProjectTaskEditForm(forms.ModelForm):
    class Meta:
        model = ProjectTask
        fields = ["description", "resume_ready"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
    }


class ProjectManagementForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["allocation_weight", "is_active", "toggl_tag_name"]
        labels = {
            "allocation_weight": "Weight",
            "is_active": "Active",
            "toggl_tag_name": "Tag Name",
        }
        widgets = {
            "allocation_weight": forms.NumberInput(attrs={"style": "width: 5rem;"}),
            "toggl_tag_name": forms.TextInput(
                attrs={
                    "style": "width: 10rem;",
                    "autocomplete": "off",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "data-dashlane-ignore": "true",
                    "data-dashlane-autofill": "false",
                    "data-dashlane-disabled-on-field": "true",
                    "data-form-type": "other",
                }
            ),
        }


class ProjectChecklistForm(forms.ModelForm):
    class Meta:
        model = ProjectChecklist
        fields = ["notes", "updated_at"]
        labels = {"updated_at": "Updated date"}
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 4}),
            "updated_at": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date"},
            ),
        }


class ChecklistItemForm(forms.ModelForm):
    class Meta:
        model = ChecklistItem
        fields = [
            "name",
            "guidance",
            "review_interval_days",
        ]
        widgets = {
            "guidance": forms.Textarea(attrs={"rows": 2}),
            "review_interval_days": forms.NumberInput(attrs={"min": 0}),
        }


ChecklistItemFormSet = modelformset_factory(
    ChecklistItem,
    form=ChecklistItemForm,
    extra=0,
    can_delete=True,
)


class ProjectActionItemForm(forms.ModelForm):
    class Meta:
        model = ProjectActionItem
        fields = ["description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}


ProjectTaskEditFormSet = inlineformset_factory(
    Project,
    ProjectTask,
    form=ProjectTaskEditForm,
    extra=1,
    can_delete=False,
    can_order=True,
)


class EducationEditForm(forms.ModelForm):
    class Meta:
        model = Education
        fields = [
            "school",
            "degree",
            "field_of_study",
            "start_date",
            "end_date",
            "graduated",
            "gpa",
            "honors",
            "description",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 5}),
        }

    def clean(self) -> Any:
        """Validates the model state."""
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "End date cannot be before the start date.")
        return cleaned_data


class CourseEditForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["title", "code", "description", "grade", "resume_ready"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
        }


class CourseSkillsEditForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["skills"]
        widgets = {
            "skills": forms.SelectMultiple(attrs={"size": 8}),
        }


class SearchTermForm(forms.ModelForm):
    class Meta:
        model = SearchTerm
        fields = ["term", "active"]


class SearchPathForm(forms.ModelForm):
    class Meta:
        model = SearchPath
        fields = ["url", "active"]


class JobPostingForm(forms.ModelForm):
    class Meta:
        model = JobPosting
        fields = ["title", "company_name", "url", "description", "apply_to"]
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "readonly": "readonly",
                }
            ),
            "company_name": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "readonly": "readonly",
                }
            ),
        }


class JobPostingCreateForm(forms.ModelForm):
    class Meta:
        model = JobPosting
        fields = ["title", "company_name", "url", "description"]
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                }
            ),
            "company_name": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                }
            ),
            "url": forms.URLInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "rows": 14,
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                }
            ),
        }


class ApplicationEmailTypeForm(forms.ModelForm):
    class Meta:
        model = ApplicationEmail
        fields = ["email_type"]


class ApplicationProgressForm(forms.ModelForm):
    class Meta:
        model = Application
        fields = ["outcome", "stage"]


class InterviewPracticeSessionForm(forms.ModelForm):
    class Meta:
        model = InterviewPracticeSession
        fields = ["interview_type", "interview_email"]

    def __init__(self, *args: Any, application: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        self.application = application
        self.instance.application = application
        self.fields["interview_email"].queryset = application.emails.filter(
            email_type=ApplicationEmail.EmailType.INTERVIEW
        ).order_by("-received_at", "-pk")
        self.fields["interview_email"].label_from_instance = lambda email: (
            f"{email.subject or '(No subject)'} — {timezone.localtime(email.received_at).strftime('%Y-%m-%d %I:%M %p')}"
        )
        self.fields["interview_email"].required = False
        self.fields["interview_email"].label = "Interview Request email (optional)"

    def clean_interview_email(self) -> Any:
        """Executes this callable."""
        interview_email = self.cleaned_data.get("interview_email")
        if interview_email is None:
            return None
        if interview_email.application_id != self.application.pk:
            raise forms.ValidationError("Choose an Interview Request email from this application.")
        if interview_email.email_type != ApplicationEmail.EmailType.INTERVIEW:
            raise forms.ValidationError("Choose an email classified as Interview Request.")
        return interview_email


class ApplicationCompanyForm(forms.ModelForm):
    class Meta:
        model = Application
        fields = ["company", "stop_reason"]
        widgets = {
            "company": forms.Select(
                attrs={
                    "id": "application-company-select",
                }
            ),
            "stop_reason": forms.Select(
                attrs={
                    "id": "application-stop-reason",
                }
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        self.fields["company"].queryset = Company.objects.order_by("name", "pk")


class ApplicationSubmittedForm(forms.Form):
    submitted_date = forms.DateField(
        label="Submit date",
        required=False,
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={
                "id": "application-submitted-date",
                "type": "date",
                "autocomplete": "new-password",
                "class": "autofill-blocked",
                "data-form-type": "other",
                "data-lpignore": "true",
                "data-1p-ignore": "true",
                "data-bwignore": "true",
                "readonly": "readonly",
            },
        ),
    )


class ApplicationCoverLetterForm(forms.ModelForm):
    class Meta:
        model = Application
        fields = ["cover_letter"]
        widgets = {
            "cover_letter": forms.Textarea(
                attrs={
                    "id": "application-cover-letter",
                    "rows": 18,
                    "style": "width: min(100%, 52rem);",
                }
            ),
        }


class SkillForm(forms.ModelForm):
    class Meta:
        model = Skill
        fields = ["name", "type", "rating", "resume_ready", "updated"]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "style": "width: 12rem;",
                },
            ),
            "updated": forms.DateInput(
                format="%Y-%m-%d",
                attrs={
                    "type": "date",
                    "autocomplete": "off",
                    "data-form-type": "other",
                },
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    def clean_name(self) -> Any:
        """Executes this callable."""
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise ValidationError("Invalid Name")
        return name

    def clean_rating(self) -> Any:
        """Executes this callable."""
        rating = self.cleaned_data.get("rating")
        return 0 if rating in (None, "") else rating


SkillFormSet = modelformset_factory(
    Skill,
    form=SkillForm,
    extra=0,
    can_delete=True,
)


class PlatformForm(forms.ModelForm):
    class Meta:
        model = Platform
        fields = ["name", "url", "job_search_enabled"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    def clean_name(self) -> Any:
        """Executes this callable."""
        return self.cleaned_data.get("name") or ""


class PlatformCreateForm(PlatformForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        for field_name in ("name", "url"):
            self.fields[field_name].widget.attrs.update(
                {
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "data-dashlane-ignore": "true",
                    "data-dashlane-autofill": "false",
                    "data-dashlane-disabled-on-field": "true",
                    "readonly": "readonly",
                }
            )


PlatformFormSet = modelformset_factory(
    Platform,
    form=PlatformForm,
    extra=0,
    can_delete=True,
)


NULL_BOOLEAN_CHOICES = (
    ("", "Unknown"),
    ("true", "Yes"),
    ("false", "No"),
)


class PlatformSkillForm(forms.ModelForm):
    available = forms.TypedChoiceField(
        choices=NULL_BOOLEAN_CHOICES,
        coerce=lambda value: {
            "true": True,
            "false": False,
            "": None,
            None: None,
        }.get(value, None),
        empty_value=None,
        required=False,
    )
    listed = forms.TypedChoiceField(
        choices=NULL_BOOLEAN_CHOICES,
        coerce=lambda value: {
            "true": True,
            "false": False,
            "": None,
            None: None,
        }.get(value, None),
        empty_value=None,
        required=False,
    )

    class Meta:
        model = PlatformSkill
        fields = ["available", "listed", "updated"]
        widgets = {
            "updated": forms.DateInput(
                format="%Y-%m-%d",
                attrs={
                    "type": "date",
                    "autocomplete": "off",
                    "data-form-type": "other",
                },
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

        for field_name in ("available", "listed"):
            value = getattr(self.instance, field_name, None)
            self.initial[field_name] = (
                "true" if value is True else "false" if value is False else ""
            )


PlatformSkillFormSet = modelformset_factory(
    PlatformSkill,
    form=PlatformSkillForm,
    extra=0,
    can_delete=False,
)


class PlatformFeatureForm(forms.ModelForm):
    available = forms.TypedChoiceField(
        choices=NULL_BOOLEAN_CHOICES,
        coerce=lambda value: {
            "true": True,
            "false": False,
            "": None,
            None: None,
        }.get(value, None),
        empty_value=None,
        required=False,
    )

    class Meta:
        model = PlatformFeature
        fields = ["available", "updated"]
        widgets = {
            "updated": forms.DateInput(
                format="%Y-%m-%d",
                attrs={
                    "type": "date",
                    "autocomplete": "off",
                    "data-form-type": "other",
                },
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

        value = getattr(self.instance, "available", None)
        self.initial["available"] = (
            "true" if value is True else "false" if value is False else ""
        )


PlatformFeatureFormSet = modelformset_factory(
    PlatformFeature,
    form=PlatformFeatureForm,
    extra=0,
    can_delete=False,
)


class DurationWidget(forms.MultiWidget):
    template_name = "app/widgets/duration_widget.html"

    def __init__(self, attrs: Any=None) -> None:
        """Initializes the instance."""
        widget_attrs = {
            "min": 0,
            "style": "width: 4rem;",
        }
        widgets = [
            forms.NumberInput(attrs={**widget_attrs, "placeholder": "Months"}),
            forms.NumberInput(attrs={**widget_attrs, "placeholder": "Weeks"}),
            forms.NumberInput(attrs={**widget_attrs, "placeholder": "Days"}),
        ]
        super().__init__(widgets, attrs)

    def decompress(self, value: Any) -> list[Any]:
        """Executes this callable."""
        if not value:
            return [None, None, None]
        if isinstance(value, str):
            value = parse_duration(value)
        if value is None:
            return [None, None, None]

        total_days = int(value.total_seconds()) // 86400
        months = total_days // 30
        remaining_days = total_days % 30
        weeks = remaining_days // 7
        days = remaining_days % 7
        return [months, weeks, days]


class DurationFormField(forms.MultiValueField):
    widget = DurationWidget

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        fields = [
            forms.IntegerField(min_value=0, required=False),
            forms.IntegerField(min_value=0, required=False),
            forms.IntegerField(min_value=0, required=False),
        ]
        super().__init__(fields=fields, require_all_fields=False, *args, **kwargs)

    def compress(self, data_list: Any) -> Any:
        """Executes this callable."""
        if not data_list or all(value in (None, "") for value in data_list):
            return None

        months, weeks, days = [int(value or 0) for value in data_list]
        return timedelta(days=(months * 30) + (weeks * 7) + days)


class FeatureForm(forms.ModelForm):
    wait = DurationFormField(required=False)

    class Meta:
        model = Feature
        fields = ["name", "wait", "updated"]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "style": "width: 10rem;",
                },
            ),
            "updated": forms.DateInput(
                format="%Y-%m-%d",
                attrs={
                    "type": "date",
                    "autocomplete": "off",
                    "data-form-type": "other",
                },
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False


class FeatureCreateForm(FeatureForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        self.fields["name"].widget.attrs.update(
            {
                "autocomplete": "new-password",
                "class": "autofill-blocked",
                "data-form-type": "other",
                "data-lpignore": "true",
                "data-1p-ignore": "true",
                "data-bwignore": "true",
                "data-dashlane-ignore": "true",
                "data-dashlane-autofill": "false",
                "data-dashlane-disabled-on-field": "true",
                "readonly": "readonly",
            }
        )


class FeatureNotesForm(forms.ModelForm):
    """Edits the notes for a single Feature."""

    class Meta:
        model = Feature
        fields = ["notes"]
        widgets = {
            "notes": forms.Textarea(
                attrs={
                    "rows": 6,
                    "style": "width: min(48rem, 100%);",
                },
            ),
        }


FeatureFormSet = modelformset_factory(
    Feature,
    form=FeatureForm,
    extra=0,
    can_delete=False,
)


class ProfessionalForm(forms.ModelForm):
    wait = DurationFormField(required=False)

    class Meta:
        model = Professional
        fields = [
            "name",
            "linkedin_url",
            "carrollconnect_url",
            "email",
            "phone",
            "wait",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "readonly": "readonly",
                    "style": "width: 14rem;",
                }
            ),
            "linkedin_url": forms.URLInput(
                attrs={"autocomplete": "off", "style": "width: 22rem;"}
            ),
            "carrollconnect_url": forms.URLInput(
                attrs={"autocomplete": "off", "style": "width: 22rem;"}
            ),
            "email": forms.EmailInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "readonly": "readonly",
                    "style": "width: 18rem;",
                }
            ),
            "phone": forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "readonly": "readonly",
                    "style": "width: 12rem;",
                }
            ),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field_name in (
            "linkedin_url",
            "carrollconnect_url",
            "email",
            "phone",
            "wait",
        ):
            if field_name in self.fields:
                self.fields[field_name].required = False

    def clean_name(self) -> Any:
        """Executes this callable."""
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise ValidationError("Invalid Name")
        return name


class RecruiterForm(ProfessionalForm):
    class Meta(ProfessionalForm.Meta):
        model = Recruiter
        fields = ["name", "linkedin_url", "email", "phone", "wait"]


class ProfessionalConnectForm(forms.ModelForm):
    class Meta:
        model = Connect
        fields = ["invite_date", "meeting_at", "meeting_end", "rating", "notes"]
        widgets = {
            "invite_date": forms.DateInput(
                format="%Y-%m-%d",
                attrs={
                    "type": "date",
                    "autocomplete": "off",
                    "class": "autofill-blocked",
                    "data-form-type": "other",
                    "data-lpignore": "true",
                    "data-1p-ignore": "true",
                    "data-bwignore": "true",
                    "readonly": "readonly",
                },
            ),
            "meeting_at": forms.DateTimeInput(
                format="%Y-%m-%dT%H:%M",
                attrs={"type": "datetime-local"},
            ),
            "meeting_end": forms.DateTimeInput(
                format="%Y-%m-%dT%H:%M",
                attrs={"type": "datetime-local"},
            ),
            "notes": forms.Textarea(attrs={"rows": 3, "style": "width: 20rem;"}),
        }

    def __init__(self, *args: Any, require_invite_date: Any=False, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field_name in ("meeting_at", "meeting_end", "rating"):
            self.fields[field_name].required = False
        self.fields["invite_date"].required = require_invite_date
        for field_name in ("meeting_at", "meeting_end"):
            self.fields[field_name].input_formats = ["%Y-%m-%dT%H:%M"]

    def _clean_local_datetime(self, field_name: Any) -> Any:
        """Executes this callable."""
        value = self.cleaned_data.get(field_name)
        if value is None:
            return None

        raw_value = self.data.get(self.add_prefix(field_name))
        if raw_value:
            try:
                local_value = datetime.strptime(raw_value, "%Y-%m-%dT%H:%M")
            except ValueError:
                return value
            return timezone.make_aware(local_value, MOUNTAIN_TIME_ZONE)

        return timezone.localtime(value, MOUNTAIN_TIME_ZONE)

    def clean_meeting_at(self) -> Any:
        """Executes this callable."""
        return self._clean_local_datetime("meeting_at")

    def clean_meeting_end(self) -> Any:
        """Executes this callable."""
        return self._clean_local_datetime("meeting_end")

    def clean(self) -> Any:
        """Validates the model state."""
        cleaned_data = super().clean()
        meeting_at = cleaned_data.get("meeting_at")
        meeting_end = cleaned_data.get("meeting_end")

        if meeting_at is not None and meeting_end is None:
            cleaned_data["meeting_end"] = meeting_at + timedelta(hours=1)

        return cleaned_data


class RecruiterConnectForm(ProfessionalConnectForm):
    pass


ProfessionalFormSet = modelformset_factory(
    Professional,
    form=ProfessionalForm,
    extra=0,
    can_delete=False,
)


SearchPathFormSet = modelformset_factory(
    SearchPath,
    form=SearchPathForm,
    extra=0,
    can_delete=False,
)


class FeatureLinkForm(forms.ModelForm):
    url = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={
                "style": "width: 28rem;",
            },
        ),
    )

    class Meta:
        model = FeatureLink
        fields = ["url"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the instance."""
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    def clean_url(self) -> Any:
        """Executes this callable."""
        url = (self.cleaned_data.get("url") or "").strip()
        if not url:
            raise ValidationError("This field is required.")
        return url


FeatureLinkFormSet = modelformset_factory(
    FeatureLink,
    form=FeatureLinkForm,
    extra=0,
    can_delete=False,
)
