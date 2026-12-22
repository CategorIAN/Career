from typing import Any
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMessage
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.db.models import (
    Case,
    Count,
    Exists,
    F,
    IntegerField,
    Max,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.conf import settings
from django.urls import reverse
from django.utils.dateparse import parse_date, parse_datetime
from django.utils import timezone
from datetime import date, datetime, timedelta, UTC
from calendar import monthrange
from email.utils import parseaddr, parsedate_to_datetime
import hashlib
import json
import logging
import re
from django.views.decorators.http import require_POST, require_http_methods
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.clickjacking import xframe_options_sameorigin
from urllib.parse import urlencode, urljoin
from zoneinfo import ZoneInfo

from .forms import (
    ApplicationCoverLetterForm,
    ApplicationCompanyForm,
    ApplicationEmailTypeForm,
    ApplicationProgressForm,
    InterviewPracticeSessionForm,
    ApplicationSubmittedForm,
    CompanyForm,
    ChecklistItemForm,
    ChecklistItemFormSet,
    CourseEditForm,
    CourseSkillsEditForm,
    ContactForm,
    EducationEditForm,
    FeatureForm,
    FeatureFormSet,
    FeatureCreateForm,
    FeatureLinkForm,
    FeatureLinkFormSet,
    FeatureNotesForm,
    JobPostingCreateForm,
    JobPostingForm,
    PlatformCreateForm,
    PlatformForm,
    PlatformFeatureFormSet,
    PlatformFormSet,
    PlatformSkillFormSet,
    ProfessionalConnectForm,
    ProfessionalForm,
    ProjectCoreEditForm,
    ProjectDetailsEditForm,
    ProjectActionItemForm,
    ProjectChecklistForm,
    ProjectSkillsEditForm,
    ProjectManagementForm,
    ProjectTaskEditFormSet,
    RecruiterConnectForm,
    RecruiterForm,
    RoleCoreEditForm,
    RoleDetailsEditForm,
    RoleSkillsEditForm,
    RoleTaskEditFormSet,
    SearchPathForm,
    SearchPathFormSet,
    SearchTermForm,
    SkillForm,
    SkillFormSet,
)
from .models import (
    Application,
    ApplicationEmail,
    InterviewPracticeMessage,
    InterviewPracticeSession,
    Company,
    Course,
    Direction,
    Feature,
    FeatureLink,
    JobPosting,
    Platform,
    PlatformFeature,
    PlatformSkill,
    Professional,
    Recruiter,
    Connect,
    Skill,
    Education,
    Residency,
    Role,
    ProfileSetting,
    Project,
    ProjectActionItem,
    ProjectChecklist,
    ChecklistItem,
    TogglSyncStatus,
    TogglTimeEntry,
    Reference,
    FreelancerProject,
    FreelancerSkill,
    ProjectTask,
    RoleTask,
    SearchPath,
    SearchObservation,
    SearchTerm,
    Supervisor,
)
from .services.google_calendar import delete_meeting_event, sync_professional_connect
from .services.google_auth import GoogleAuthError
from .services.cover_letter import CoverLetterError, generate_cover_letter
from .services.cover_letter_pdf import (
    CoverLetterPDFError,
    build_cover_letter_pdf,
    cover_letter_filename,
)
from .services.job_evaluation import JobEvaluationError, evaluate_job_posting
from .services.gmail import (
    GmailError,
    apply_labels_and_archive,
    get_email,
    get_or_create_label,
    search_emails,
)
from .services.application_emails import refresh_application_email_html
from .services.search_paths import (
    create_company_search_paths,
    create_platform_search_paths,
    create_search_term_search_paths,
)
from .services.project_management import review_is_due, seed_default_checklist_items
from .services.toggl import (
    TogglSyncError,
    default_import_days,
    sync_toggl_time_entries,
    toggl_is_configured,
)
from .services.interview_practice import (
    InterviewPracticeError,
    build_interview_context,
    generate_interview_feedback,
    generate_interviewer_response,
    start_interview,
)
from .access import is_career_administrator

from freelancersdk.session import Session
from freelancersdk.resources.projects import search_projects
from freelancersdk.resources.projects.exceptions import ProjectsNotFoundException
from freelancersdk.resources.projects.helpers import create_get_projects_project_details_object


SEARCH_PAGE_SIZE = 10
SEARCH_API_RESULT_LIMIT = 50
GMAIL_INBOX_PAGE_SIZE = 20
CAREER_PROJECT_GITHUB_URL = "https://github.com/CategorIAN/Career"
SEARCH_CACHE_TIMEOUT = 60 * 60
FREELANCER_RATE_LIMIT_MESSAGE = (
    "Freelancer has temporarily rate-limited project searches. Please try again later."
)
CONTACT_SUBMISSION_LIMIT = 5
CONTACT_SUBMISSION_WINDOW_SECONDS = 60 * 60


logger = logging.getLogger(__name__)


def _normalized_email_address(value: Any) -> Any:
    """Executes this callable."""
    return parseaddr(value or "")[1].strip().lower()


def _email_received_at(email: Any) -> Any:
    """Executes this callable."""
    if email.get("received_at") is not None:
        return email["received_at"]
    try:
        received_at = parsedate_to_datetime(email.get("sent_received_date", ""))
    except (TypeError, ValueError, IndexError):
        received_at = None
    if received_at is None:
        return timezone.now()
    if timezone.is_naive(received_at):
        return timezone.make_aware(received_at, UTC)
    return received_at


def _normalized_gmail_page_token(value: Any) -> str | None:
    """Return a usable Gmail pagination token or ``None`` for blank placeholders."""
    token = str(value or "").strip()
    return token if token and token.lower() != "none" else None


def _applications_for_sender(sender_email: Any) -> Any:
    """Executes this callable."""
    sender_matches = ApplicationEmail.objects.filter(
        application_id=OuterRef("pk"),
        sender__iexact=sender_email,
    )
    return (
        Application.objects.select_related("company", "job_posting")
        .annotate(sender_matches=Exists(sender_matches))
        .order_by("-sender_matches", "-created", "-pk")
    )
USER_TIMEZONE = ZoneInfo("America/Denver")


def _sync_connection_after_save(connection: Any) -> bool:
    """Executes this callable."""
    try:
        results = sync_professional_connect(connection)
    except Exception:
        logger.exception(
            "Google Calendar sync failed after saving connection %s.", connection.pk
        )
        return False

    if any(result["status"] == "error" for result in results.values()):
        logger.warning("Google Calendar sync failed for connection %s: %s", connection.pk, results)
        return False
    return True


def _delete_connection_with_google_event(connection: Any) -> None:
    """Executes this callable."""
    if connection.google_meeting_event_id:
        try:
            delete_meeting_event(connection)
        except Exception:
            logger.exception(
                "Google Calendar deletion failed for connection %s.", connection.pk
            )
    connection.delete()


def _calendar_datetime_value(datetime_value: Any) -> Any:
    """Executes this callable."""
    if timezone.is_naive(datetime_value):
        datetime_value = timezone.make_aware(datetime_value, USER_TIMEZONE)
    return timezone.localtime(datetime_value, USER_TIMEZONE).replace(tzinfo=None).isoformat()


def _meeting_conflict_message(error_messages: Any) -> Any:
    """Executes this callable."""
    return next(
        (
            str(error_message)
            for error_message in error_messages
            if "conflicts with another scheduled Connection" in str(error_message)
            or "conflicts with \"" in str(error_message)
        ),
        None,
    )


def _join_copy_parts(parts: Any) -> Any:
    """Executes this callable."""
    return "\n".join(part for part in parts if part).strip()


def _format_month_year(date_value: Any) -> Any:
    """Executes this callable."""
    if not date_value:
        return ""
    return date_value.strftime("%B %Y")


def _format_date_range(start_date: Any, end_date: Any=None, is_current: Any=False) -> Any:
    """Executes this callable."""
    start_text = _format_month_year(start_date)
    end_text = "Present" if is_current else _format_month_year(end_date)

    if start_text and end_text:
        return f"{start_text} - {end_text}"
    if start_text:
        return start_text
    return end_text


def _build_date_copy_payload(date_value: Any) -> dict[str, Any]:
    """Executes this callable."""
    if not date_value:
        return {
            "display": "",
            "month": "",
            "day": "",
            "year": "",
        }

    return {
        "display": f"{date_value.strftime('%B')} {date_value.day}, {date_value.year}",
        "month": date_value.strftime("%B"),
        "day": str(date_value.day),
        "year": str(date_value.year),
    }


def _format_location_from_company(company: Any) -> Any:
    """Executes this callable."""
    return _format_location_from_address(getattr(company, "address", None))


def _format_location_from_address(address: Any) -> Any:
    """Executes this callable."""
    city = getattr(address, "city", None) if address else None
    state = getattr(city, "state", None) if city else None

    if city and state:
        return f"{city.name}, {state.abbreviation}"
    if city:
        return city.name
    return ""


def _build_address_copy_payload(address: Any) -> dict[str, Any]:
    """Executes this callable."""
    city = getattr(address, "city", None) if address else None
    state = getattr(city, "state", None) if city else None

    street_1 = address.street_1.strip() if address and address.street_1 else ""
    street_2 = address.street_2.strip() if address and address.street_2 else ""
    city_name = city.name.strip() if city and city.name else ""
    state_name = state.name.strip() if state and state.name else ""
    state_code = state.abbreviation.strip() if state and state.abbreviation else ""
    postal_code = address.postal_code.strip() if address and address.postal_code else ""

    return {
        "street_1": street_1,
        "street_2": street_2,
        "city": city_name,
        "state_name": state_name,
        "state": state_code,
        "postal_code": postal_code,
        "location": ", ".join(part for part in [city_name, state_code] if part),
        "full": _join_copy_parts(
            [
                street_1,
                street_2,
                (
                    f"{city_name}, {state_code} {postal_code}".strip()
                    if city_name and state_code
                    else " ".join(
                        part for part in [city_name, state_code, postal_code] if part
                    )
                ),
            ]
        ),
    }


def _build_company_address_copy_payload(company: Any) -> Any:
    """Executes this callable."""
    return _build_address_copy_payload(getattr(company, "address", None))


def _format_pay_amount(amount: Any) -> Any:
    """Executes this callable."""
    if not amount:
        return ""
    return f"${amount:,.2f}"


def _build_role_copy_payload(role: Any) -> dict[str, Any]:
    """Executes this callable."""
    task_lines = [f"- {task.description}" for task in role.tasks.all()]
    skills_text = ", ".join(skill.name for skill in role.skills.all())
    address_payload = _build_company_address_copy_payload(role.company)
    location_text = address_payload["location"]
    date_range = _format_date_range(role.start_date, role.end_date, role.current)
    start_date_payload = _build_date_copy_payload(role.start_date)
    end_date_payload = (
        {
            "display": "Present",
            "month": "",
            "day": "",
            "year": "",
        }
        if role.current
        else _build_date_copy_payload(role.end_date)
    )
    starting_pay = _format_pay_amount(role.starting_pay)
    ending_pay = _format_pay_amount(role.ending_pay)
    pay_frequency = role.get_pay_frequency_display()
    pay_lines = [
        f"Starting pay: {starting_pay}" if starting_pay else "",
        f"Ending pay: {ending_pay}" if ending_pay else "",
        f"Pay frequency: {pay_frequency}" if pay_frequency else "",
    ]
    pay_text = "\n".join(line for line in pay_lines if line)
    supervisor_lines = []

    for supervisor in role.supervisors.all():
        supervisor_parts = [
            supervisor.name,
            supervisor.title,
            supervisor.email,
            supervisor.phone,
        ]
        supervisor_text = " | ".join(part for part in supervisor_parts if part)
        if supervisor_text:
            supervisor_lines.append(supervisor_text)

    supervisors_text = "\n".join(supervisor_lines)

    copy_all = _join_copy_parts(
        [
            role.title,
            role.company.name,
            f"Website: {role.company.website}" if role.company.website else "",
            f"Phone: {role.company.phone}" if role.company.phone else "",
            location_text,
            date_range,
            "",
            f"Description:\n{role.description}" if role.description else "",
            (
                "Responsibilities:\n" + "\n".join(task_lines)
                if task_lines
                else ""
            ),
            f"Skills:\n{skills_text}" if skills_text else "",
            (
                f"Reason for leaving:\n{role.reason_for_leaving}"
                if role.reason_for_leaving
                else ""
            ),
            f"Pay:\n{pay_text}" if pay_text else "",
            f"Supervisors:\n{supervisors_text}" if supervisors_text else "",
        ]
    )

    return {
        "title": role.title,
        "company": role.company.name,
        "website": role.company.website,
        "phone": role.company.phone,
        "street_1": address_payload["street_1"],
        "street_2": address_payload["street_2"],
        "city": address_payload["city"],
        "state_name": address_payload["state_name"],
        "state": address_payload["state"],
        "postal_code": address_payload["postal_code"],
        "address": address_payload["full"],
        "location": location_text,
        "date_range": date_range,
        "start_date": start_date_payload["display"],
        "start_month": start_date_payload["month"],
        "start_day": start_date_payload["day"],
        "start_year": start_date_payload["year"],
        "end_date": end_date_payload["display"],
        "end_month": end_date_payload["month"],
        "end_day": end_date_payload["day"],
        "end_year": end_date_payload["year"],
        "description": role.description.strip(),
        "tasks": "\n".join(task_lines),
        "skills": skills_text,
        "reason_for_leaving": role.reason_for_leaving.strip(),
        "starting_pay": starting_pay,
        "ending_pay": ending_pay,
        "pay_frequency": pay_frequency,
        "pay": pay_text,
        "supervisors": supervisors_text,
        "all": copy_all,
    }


def _build_residency_copy_payload(residency: Any) -> dict[str, Any]:
    """Executes this callable."""
    address_payload = _build_address_copy_payload(residency.address)
    location_text = address_payload["location"]
    date_range = _format_date_range(
        residency.start_date,
        residency.end_date,
        residency.current,
    )
    start_date_payload = _build_date_copy_payload(residency.start_date)
    end_date_payload = (
        {
            "display": "Present",
            "month": "",
            "day": "",
            "year": "",
        }
        if residency.current
        else _build_date_copy_payload(residency.end_date)
    )

    copy_all = _join_copy_parts(
        [
            location_text,
            date_range,
            f"Address:\n{address_payload['full']}" if address_payload["full"] else "",
            f"Notes:\n{residency.notes}" if residency.notes else "",
        ]
    )

    return {
        "street_1": address_payload["street_1"],
        "street_2": address_payload["street_2"],
        "city": address_payload["city"],
        "state_name": address_payload["state_name"],
        "state": address_payload["state"],
        "postal_code": address_payload["postal_code"],
        "address": address_payload["full"],
        "location": location_text,
        "date_range": date_range,
        "start_date": start_date_payload["display"],
        "start_month": start_date_payload["month"],
        "start_day": start_date_payload["day"],
        "start_year": start_date_payload["year"],
        "end_date": end_date_payload["display"],
        "end_month": end_date_payload["month"],
        "end_day": end_date_payload["day"],
        "end_year": end_date_payload["year"],
        "notes": residency.notes.strip(),
        "all": copy_all,
    }


def _build_project_copy_payload(project: Any) -> dict[str, Any]:
    """Executes this callable."""
    task_lines = [f"- {task.description}" for task in project.tasks.all()]
    skills_text = ", ".join(skill.name for skill in project.skills.all())
    date_range = _format_date_range(project.start_date, project.end_date, not project.end_date)
    start_date_payload = _build_date_copy_payload(project.start_date)
    end_date_payload = (
        {
            "display": "Present",
            "month": "",
            "day": "",
            "year": "",
        }
        if not project.end_date
        else _build_date_copy_payload(project.end_date)
    )

    copy_all = _join_copy_parts(
        [
            project.title,
            date_range,
            "",
            f"Short description:\n{project.short_description}"
            if project.short_description
            else "",
            f"Description:\n{project.description}" if project.description else "",
            f"GitHub URL:\n{project.github_url}" if project.github_url else "",
            f"Live URL:\n{project.live_url}" if project.live_url else "",
            "Tasks:\n" + "\n".join(task_lines) if task_lines else "",
            f"Skills:\n{skills_text}" if skills_text else "",
        ]
    )

    return {
        "title": project.title,
        "date_range": date_range,
        "start_date": start_date_payload["display"],
        "start_month": start_date_payload["month"],
        "start_day": start_date_payload["day"],
        "start_year": start_date_payload["year"],
        "end_date": end_date_payload["display"],
        "end_month": end_date_payload["month"],
        "end_day": end_date_payload["day"],
        "end_year": end_date_payload["year"],
        "short_description": project.short_description.strip(),
        "description": project.description.strip(),
        "github_url": project.github_url.strip(),
        "live_url": project.live_url.strip(),
        "tasks": "\n".join(task_lines),
        "skills": skills_text,
        "all": copy_all,
    }


def _build_course_copy_payload(course: Any) -> dict[str, Any]:
    """Executes this callable."""
    education = course.education
    school_name = education.school.name
    program_name = ", ".join(
        part for part in [education.degree, education.field_of_study] if part
    )
    skills_text = ", ".join(skill.name for skill in course.skills.all())

    copy_all = _join_copy_parts(
        [
            course.title,
            f"Course code:\n{course.code}" if course.code else "",
            f"School:\n{school_name}",
            f"Program:\n{program_name}" if program_name else "",
            f"Description:\n{course.description}" if course.description else "",
            f"Grade:\n{course.grade}" if course.grade else "",
            f"Skills:\n{skills_text}" if skills_text else "",
        ]
    )

    return {
        "title": course.title,
        "code": course.code.strip(),
        "school": school_name,
        "program": program_name,
        "description": course.description.strip(),
        "grade": course.grade.strip(),
        "skills": skills_text,
        "all": copy_all,
    }


def home_view(request: Any) -> Any:
    """Executes this callable."""
    professional_summary = (
        ProfileSetting.objects.filter(key="resume_summary")
        .values_list("value", flat=True)
        .first()
        or ""
    )
    return render(
        request,
        "app/home.html",
        {"professional_summary": professional_summary},
    )


def site_flowchart_view(request: Any) -> Any:
    """Render the map of Career pages and their interactions."""
    return render(request, "app/site_flowchart.html")


def _contact_rate_limit_key(request: Any) -> Any:
    """Executes this callable."""
    client_address = request.META.get("REMOTE_ADDR", "unknown")
    address_hash = hashlib.sha256(client_address.encode("utf-8")).hexdigest()
    return f"contact-submissions:{address_hash}"


def _contact_submission_is_rate_limited(request: Any) -> Any:
    """Executes this callable."""
    cache_key = _contact_rate_limit_key(request)
    if cache.add(cache_key, 1, timeout=CONTACT_SUBMISSION_WINDOW_SECONDS):
        return False

    try:
        submissions = cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, 1, timeout=CONTACT_SUBMISSION_WINDOW_SECONDS)
        return False
    return submissions > CONTACT_SUBMISSION_LIMIT


@require_http_methods(["GET", "POST"])
def contact_view(request: Any) -> Any:
    """Executes this callable."""
    form = ContactForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["website"]:
            form.add_error(None, "Unable to submit this inquiry.")
        elif _contact_submission_is_rate_limited(request):
            form.add_error(
                None,
                "Too many inquiries were submitted from this address. Please try again later.",
            )
        else:
            recipient = (getattr(settings, "BUSINESS_CONTACT_EMAIL", "") or "").strip()
            smtp_user = (getattr(settings, "EMAIL_HOST_USER", "") or "").strip()
            smtp_password = getattr(settings, "EMAIL_HOST_PASSWORD", "") or ""
            if not recipient or not smtp_user or not smtp_password:
                logger.error("Contact form SMTP configuration is incomplete.")
                form.add_error(
                    None,
                    "The inquiry could not be sent at this time. Please try again later.",
                )
            else:
                visitor_name = form.cleaned_data["name"]
                visitor_email = form.cleaned_data["email"]
                visitor_subject = form.cleaned_data["subject"]
                visitor_message = form.cleaned_data["message"]
                email = EmailMessage(
                    subject=f"Kessler Computing inquiry: {visitor_subject}",
                    body=(
                        f"Name: {visitor_name}\n"
                        f"Email: {visitor_email}\n"
                        f"Subject: {visitor_subject}\n\n"
                        f"Message:\n{visitor_message}"
                    ),
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[settings.BUSINESS_CONTACT_EMAIL],
                    reply_to=[visitor_email],
                )
                try:
                    sent_count = email.send()
                except Exception:
                    logger.exception("Contact form email delivery failed.")
                    sent_count = 0
                if sent_count:
                    messages.success(
                        request,
                        "Thanks for reaching out. Your inquiry has been sent.",
                    )
                    return redirect("contact")
                form.add_error(
                    None,
                    "The inquiry could not be sent at this time. Please try again later.",
                )
    return render(request, "app/contact.html", {"form": form})


def _create_platform_skills_for_platform(platform: Any) -> None:
    """Executes this callable."""
    skills = Skill.objects.all()
    PlatformSkill.objects.bulk_create(
        [
            PlatformSkill(
                platform=platform,
                skill=skill,
            )
            for skill in skills
        ]
    )


def _create_platform_features_for_platform(platform: Any) -> None:
    """Executes this callable."""
    features = Feature.objects.all()
    PlatformFeature.objects.bulk_create(
        [
            PlatformFeature(
                platform=platform,
                feature=feature,
            )
            for feature in features
        ]
    )


def _create_platform_skills_for_skill(skill: Any) -> None:
    """Executes this callable."""
    platforms = Platform.objects.all()
    PlatformSkill.objects.bulk_create(
        [
            PlatformSkill(
                platform=platform,
                skill=skill,
            )
            for platform in platforms
        ]
    )


def skill_formset_view(request: Any, *, portfolio_editing: bool=False) -> Any:
    """Executes this callable."""
    selected_skill_id = request.POST.get("skill_id") or request.GET.get("skill_id", "")
    selected_skill_id = selected_skill_id.strip()
    selected_platform_id = request.POST.get("platform_id") or request.GET.get("platform_id", "")
    selected_platform_id = selected_platform_id.strip()
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    queryset = Skill.objects.all().order_by(
        F("updated").asc(nulls_first=True),
        "name",
    )
    all_skills = Skill.objects.all().order_by("name", "id")
    all_platforms = Platform.objects.all().order_by("name", "id")
    selected_skill = None
    selected_platform = all_platforms.filter(pk=selected_platform_id).first() if selected_platform_id else None
    is_filtered = False
    show_add_skill_modal = False

    if selected_skill_id:
        selected_skill = all_skills.filter(pk=selected_skill_id).first()
        if selected_skill is not None:
            is_filtered = True
            page_queryset = queryset.filter(pk=selected_skill.pk)
            page_obj = None
        else:
            page_queryset = queryset.none()
            page_obj = None
    else:
        paginator = Paginator(queryset, 1)
        page_obj = paginator.get_page(page_number)
        page_queryset = page_obj.object_list

    displayed_skill = selected_skill or page_queryset.first()

    if displayed_skill is not None:
        roles_with_skill = Role.objects.filter(skills=displayed_skill).order_by("title", "id")
        roles_without_skill = Role.objects.exclude(skills=displayed_skill).order_by("title", "id")
        projects_with_skill = Project.objects.filter(skills=displayed_skill).order_by("title", "id")
        projects_without_skill = Project.objects.exclude(skills=displayed_skill).order_by("title", "id")
        course_educations = (
            Education.objects
            .filter(courses__isnull=False)
            .select_related("school")
            .distinct()
            .order_by("-end_date", "-start_date", "id")
        )
    else:
        roles_with_skill = Role.objects.none()
        roles_without_skill = Role.objects.none()
        projects_with_skill = Project.objects.none()
        projects_without_skill = Project.objects.none()
        course_educations = Education.objects.none()

    available_not_listed_filter = (
        (Q(available=True) | Q(available__isnull=True))
        & (Q(listed=False) | Q(listed__isnull=True))
    )
    listed_filter = Q(
        available=True,
        listed=True,
    )
    visible_platform_skill_filter = available_not_listed_filter | listed_filter

    if displayed_skill is not None and selected_platform is not None:
        editable_platform_skills = (
            PlatformSkill.objects
            .select_related("platform", "skill")
            .filter(platform=selected_platform)
            .filter(visible_platform_skill_filter)
        )
    else:
        editable_platform_skills = PlatformSkill.objects.none()

    if displayed_skill is not None:
        selected_skill_platform_skills = (
            PlatformSkill.objects
            .select_related("platform", "skill")
            .filter(skill=displayed_skill)
            .order_by(
                F("updated").asc(nulls_first=True),
                "platform__name",
                "skill__name",
            )
        )
    else:
        selected_skill_platform_skills = PlatformSkill.objects.none()

    platform_skill_groups = []
    if displayed_skill is not None:
        platform_skill_rows = list(selected_skill_platform_skills)
        platform_ids = [
            platform_skill.platform_id for platform_skill in platform_skill_rows
        ]
        visible_platform_skills = (
            PlatformSkill.objects.select_related("platform", "skill")
            .filter(platform_id__in=platform_ids)
            .filter(visible_platform_skill_filter)
            .order_by("platform_id", "skill__name", "skill__id")
        )
        skills_by_platform_id: dict[int, list[Any]] = {}
        for platform_skill in visible_platform_skills:
            skills_by_platform_id.setdefault(platform_skill.platform_id, []).append(
                platform_skill
            )
        for platform_skill in platform_skill_rows:
            platform_skills = skills_by_platform_id.get(platform_skill.platform_id, [])
            skills_not_listed = [
                item
                for item in platform_skills
                if item.available is not False and item.listed is not True
            ]
            skills_listed = [
                item
                for item in platform_skills
                if item.available is True and item.listed is True
            ]
            skills_not_listed.sort(
                key=lambda item: (-item.skill.rating, item.skill.name, item.skill_id)
            )
            skills_listed.sort(
                key=lambda item: (item.skill.rating, item.skill.name, item.skill_id)
            )
            platform_skill_groups.append(
                {
                    "platform": platform_skill.platform,
                    "skills_not_listed": skills_not_listed,
                    "skills_listed": skills_listed,
                }
            )

    course_groups = []
    for education in course_educations:
        courses_without_skill = education.courses.exclude(skills=displayed_skill).order_by("sort_order", "title", "id")
        courses_with_skill = education.courses.filter(skills=displayed_skill).order_by("sort_order", "title", "id")
        course_groups.append(
            {
                "education": education,
                "courses_without_skill": courses_without_skill,
                "courses_with_skill": courses_with_skill,
            }
        )

    redirect_params = {}
    if is_filtered:
        redirect_params["skill_id"] = selected_skill_id
    if selected_platform is not None:
        redirect_params["platform_id"] = selected_platform.pk
    elif page_obj is not None:
        redirect_params["page"] = page_obj.number

    def _build_redirect_url(params: Any) -> Any:
        """Executes this callable."""
        if params:
            return f"{request.path}?{urlencode(params)}"
        return request.path

    if request.method == "POST":
        new_form = SkillForm(request.POST, prefix="new")
        formset = SkillFormSet(request.POST, queryset=page_queryset)
        add_skill_requested = "add_skill" in request.POST
        delete_skill_id = request.POST.get("delete_skill", "").strip()
        save_roles_requested = "save_roles" in request.POST
        save_projects_requested = "save_projects" in request.POST
        save_courses_education_id = request.POST.get("save_courses", "").strip()
        save_platform_skills_requested = "save_platform_skills" in request.POST
        save_selected_skill_platform_skills_requested = (
            "save_selected_skill_platform_skills" in request.POST
        )
        selected_skill_platform_skill_formset = PlatformSkillFormSet(
            request.POST,
            queryset=selected_skill_platform_skills,
            prefix="selected-skill-platform-skills",
        )
        invalid_name_message = ""

        if add_skill_requested:
            if new_form.is_valid():
                with transaction.atomic():
                    skill = new_form.save()
                    _create_platform_skills_for_skill(skill)
                add_redirect_params = {"skill_id": skill.pk}
                if selected_platform is not None:
                    add_redirect_params["platform_id"] = selected_platform.pk
                return redirect(_build_redirect_url(add_redirect_params))
            invalid_name_message = "Invalid Name"
            show_add_skill_modal = True
        elif delete_skill_id:
            Skill.objects.filter(pk=delete_skill_id).delete()
            delete_redirect_params = {}
            if selected_platform is not None:
                delete_redirect_params["platform_id"] = selected_platform.pk
            return redirect(_build_redirect_url(delete_redirect_params))
        elif save_roles_requested:
            if displayed_skill is not None:
                role_ids_with_skill = request.POST.getlist("roles_with_skill")

                with transaction.atomic():
                    for role in Role.objects.filter(skills=displayed_skill).exclude(
                        pk__in=role_ids_with_skill
                    ):
                        role.skills.remove(displayed_skill)
                    for role in Role.objects.filter(pk__in=role_ids_with_skill):
                        role.skills.add(displayed_skill)
            return redirect(_build_redirect_url(redirect_params))
        elif save_projects_requested:
            if displayed_skill is not None:
                project_ids_with_skill = request.POST.getlist("projects_with_skill")

                with transaction.atomic():
                    for project in Project.objects.filter(skills=displayed_skill).exclude(
                        pk__in=project_ids_with_skill
                    ):
                        project.skills.remove(displayed_skill)
                    for project in Project.objects.filter(pk__in=project_ids_with_skill):
                        project.skills.add(displayed_skill)
            return redirect(_build_redirect_url(redirect_params))
        elif save_courses_education_id:
            if displayed_skill is not None:
                course_ids_with_skill = request.POST.getlist("courses_with_skill")

                with transaction.atomic():
                    for course in Course.objects.filter(
                        education_id=save_courses_education_id,
                        skills=displayed_skill,
                    ).exclude(pk__in=course_ids_with_skill):
                        course.skills.remove(displayed_skill)
                    for course in Course.objects.filter(
                        pk__in=course_ids_with_skill,
                        education_id=save_courses_education_id,
                    ):
                        course.skills.add(displayed_skill)
            return redirect(_build_redirect_url(redirect_params))
        elif save_platform_skills_requested:
            if selected_platform is not None:
                with transaction.atomic():
                    current_date = timezone.now().astimezone(USER_TIMEZONE).date()
                    listed_platform_skill_ids = request.POST.getlist(
                        "listed_platform_skill_ids"
                    )
                    for platform_skill in editable_platform_skills:
                        available_key = f"platform_skill_available_{platform_skill.pk}"

                        available_value = request.POST.get(available_key, "")
                        platform_skill.available = {
                            "true": True,
                            "false": False,
                            "": None,
                        }.get(available_value, None)

                        is_listed = str(platform_skill.pk) in listed_platform_skill_ids
                        if platform_skill.listed != is_listed:
                            platform_skill.listed = is_listed
                            platform_skill.updated = current_date

                        if displayed_skill is not None and platform_skill.skill_id == displayed_skill.pk:
                            platform_skill.updated = current_date
                        platform_skill.save()
            return redirect(_build_redirect_url(redirect_params))
        elif save_selected_skill_platform_skills_requested:
            if selected_skill_platform_skill_formset.is_valid():
                selected_skill_platform_skill_formset.save()
                return redirect(_build_redirect_url(redirect_params))
        else:
            is_formset_valid = formset.is_valid()

            if is_formset_valid:
                with transaction.atomic():
                    current_date = timezone.now().astimezone(USER_TIMEZONE).date()
                    for form in formset.forms:
                        skill = form.save(commit=False)
                        skill.updated = current_date
                        skill.save()
                return redirect(_build_redirect_url(redirect_params))
    else:
        new_form = SkillForm(prefix="new")
        formset = SkillFormSet(queryset=page_queryset)
        selected_skill_platform_skill_formset = PlatformSkillFormSet(
            queryset=selected_skill_platform_skills,
            prefix="selected-skill-platform-skills",
        )
        invalid_name_message = ""

    current_date = timezone.now().astimezone(USER_TIMEZONE).date()

    return render(
        request,
        "app/skill_formset.html",
        {
            "new_form": new_form,
            "formset": formset,
            "page_obj": page_obj,
            "all_skills": all_skills,
            "selected_skill": selected_skill,
            "selected_skill_id": selected_skill_id,
            "displayed_skill": displayed_skill,
            "selected_platform": selected_platform,
            "selected_platform_id": selected_platform_id,
            "is_filtered": is_filtered,
            "invalid_name_message": invalid_name_message,
            "show_add_skill_modal": show_add_skill_modal,
            "roles_with_skill": roles_with_skill,
            "roles_without_skill": roles_without_skill,
            "projects_with_skill": projects_with_skill,
            "projects_without_skill": projects_without_skill,
            "course_groups": course_groups,
            "platform_skill_groups": platform_skill_groups,
            "selected_skill_platform_skill_formset": selected_skill_platform_skill_formset,
            "current_date": current_date,
            "one_year_ago_date": _one_year_ago(current_date),
            "portfolio_editing": portfolio_editing,
            "show_skills_mode_switch": portfolio_editing,
            "skills_mode": "editing" if portfolio_editing else "",
            "skills_page_url": (
                reverse("portfolio_skills") + "?mode=editing"
                if portfolio_editing
                else reverse("skills")
            ),
            "skills_query_separator": "&" if portfolio_editing else "?",
        },
    )

def _search_paths_with_success_probability(source: Any) -> Any:
    """Executes this callable."""
    completed_observation_filter = Q(observations__complete=True) & ~Q(
        observations__job_posting__expired=True
    )
    successful_observation_filter = (
        completed_observation_filter
        & Q(observations__job_posting__isnull=False)
        & ~Q(observations__job_posting__apply_to=False)
        & (
            Q(observations__job_posting__application__isnull=True)
            | (
                Q(observations__job_posting__application__stop_reason="")
                & (
                    Q(
                        observations__job_posting__application__outcome__in=[
                            Application.Outcome.IN_PROCESS,
                            Application.Outcome.ACCEPTED,
                        ]
                    )
                    | Q(
                        observations__job_posting__application__outcome=Application.Outcome.REJECTED,
                        observations__job_posting__application__stage__in=[
                            Application.Stage.ASSESSED,
                            Application.Stage.INTERVIEWED,
                        ],
                    )
                )
            )
        )
    )
    if source is None:
        return []

    search_paths = list(
        source.search_paths.select_related("company", "platform", "search_term")
        .annotate(
            page_observation_count=Count(
                "observations",
                filter=completed_observation_filter,
            ),
            page_success_count=Count(
                "observations",
                filter=successful_observation_filter,
            ),
        )
    )
    for search_path in search_paths:
        search_path.page_success_probability = (
            search_path.page_success_count + 1
        ) / (search_path.page_observation_count + 2)
    search_paths.sort(
        key=lambda search_path: (
            -search_path.page_success_probability,
            str(search_path).casefold(),
        )
    )
    return search_paths


def _wait_months_display(wait_value: Any) -> Any:
    """Executes this callable."""
    if not wait_value:
        return ""

    months = wait_value.days / 30
    formatted_months = f"{months:.2f}".rstrip("0").rstrip(".")
    unit = "month" if months == 1 else "months"
    return f"{formatted_months} {unit}"


def _sort_by_success_probability(sources: Any) -> list[Any]:
    """Sort SearchPath sources by descending probability and then display name."""
    return sorted(
        sources,
        key=lambda source: (
            -source.success_probability,
            str(source).casefold(),
            source.pk,
        ),
    )


def platform_formset_view(request: Any) -> Any:
    """Executes this callable."""
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    queryset = Platform.objects.all()
    all_platforms = _sort_by_success_probability(list(queryset))
    selected_platform_id = request.GET.get("platform_id", "").strip()
    searched_platform = None
    if selected_platform_id:
        searched_platform = next(
            (
                platform
                for platform in all_platforms
                if str(platform.pk) == selected_platform_id
            ),
            None,
        )
        if searched_platform is not None:
            page_number = all_platforms.index(searched_platform) + 1
    paginator = Paginator(all_platforms, 1)
    page_obj = paginator.get_page(page_number)
    selected_platform = next(iter(page_obj.object_list), None)
    page_queryset = (
        queryset.filter(pk=selected_platform.pk)
        if selected_platform is not None
        else queryset.none()
    )
    platform_search_paths = _search_paths_with_success_probability(selected_platform)
    show_edit_platform_search_path_id = None
    submitted_platform_search_path_form = None

    if request.method == "POST":
        save_platform_search_path_id = request.POST.get(
            "save_platform_search_path",
            "",
        ).strip()
        add_platform_requested = "add_platform" in request.POST
        delete_platform_id = request.POST.get("delete_platform", "").strip()

        if save_platform_search_path_id:
            platform_search_path = get_object_or_404(
                SearchPath,
                pk=save_platform_search_path_id,
                platform=selected_platform,
            )
            submitted_platform_search_path_form = SearchPathForm(
                request.POST,
                instance=platform_search_path,
                prefix=f"platform-search-path-{platform_search_path.pk}",
            )
            if submitted_platform_search_path_form.is_valid():
                submitted_platform_search_path_form.save()
                return redirect(f"{request.path}?page={page_obj.number}")
            show_edit_platform_search_path_id = platform_search_path.pk
            new_form = PlatformCreateForm(prefix="new")
            formset = PlatformFormSet(queryset=page_queryset)
        else:
            new_form = PlatformCreateForm(request.POST, prefix="new")
            formset = PlatformFormSet(request.POST, queryset=page_queryset)

        if add_platform_requested:
            if new_form.is_valid():
                with transaction.atomic():
                    platform = new_form.save()
                    _create_platform_skills_for_platform(platform)
                    _create_platform_features_for_platform(platform)
                    create_platform_search_paths(platform)
                return redirect(f"{request.path}?page={page_obj.number}")
        if delete_platform_id:
            Platform.objects.filter(pk=delete_platform_id).delete()
            return redirect(f"{request.path}?page={page_obj.number}")
        if formset.is_valid():
            formset.save()
            return redirect(f"{request.path}?page={page_obj.number}")
    else:
        new_form = PlatformCreateForm(prefix="new")
        formset = PlatformFormSet(queryset=page_queryset)

    platform_search_path_forms = []
    for platform_search_path in platform_search_paths:
        search_path_form = (
            submitted_platform_search_path_form
            if (
                submitted_platform_search_path_form is not None
                and submitted_platform_search_path_form.instance.pk
                == platform_search_path.pk
            )
            else SearchPathForm(
                instance=platform_search_path,
                prefix=f"platform-search-path-{platform_search_path.pk}",
            )
        )
        platform_search_path_forms.append((platform_search_path, search_path_form))

    return render(
        request,
        "app/platform_formset.html",
        {
            "new_form": new_form,
            "formset": formset,
            "page_obj": page_obj,
            "selected_platform": selected_platform,
            "all_platforms": all_platforms,
            "searched_platform": searched_platform,
            "platform_search_paths": platform_search_paths,
            "platform_search_path_forms": platform_search_path_forms,
            "show_edit_platform_search_path_id": show_edit_platform_search_path_id,
        },
    )


def professional_formset_view(request: Any) -> Any:
    """Executes this callable."""
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    selected_professional_id = (
        request.POST.get("professional_id") or request.GET.get("professional_id", "")
    ).strip()
    queryset = Professional.objects.prefetch_related("connects")
    current_date = timezone.localdate()
    current_datetime = timezone.now()
    all_professionals = list(queryset)
    searchable_professionals = sorted(
        all_professionals,
        key=lambda professional: (professional.name.casefold(), professional.pk),
    )

    for professional in all_professionals:
        professional.wait_display = _wait_months_display(professional.wait)
    all_professionals.sort(
        key=lambda professional: (
            not professional.invite,
            professional.connect_due is None,
            professional.connect_due or current_date,
            professional.invite_due is None,
            professional.invite_due or current_date,
            professional.last_connected is None,
            professional.last_connected or current_datetime,
            professional.last_invited is None,
            professional.last_invited or current_date,
            professional.name.casefold(),
            professional.pk,
        )
    )
    selected_professional = next(
        (
            professional
            for professional in all_professionals
            if str(professional.pk) == selected_professional_id
        ),
        None,
    )
    is_filtered = selected_professional is not None
    if is_filtered:
        professionals = [selected_professional]
        page_obj = None
    else:
        paginator = Paginator(all_professionals, 1)
        page_obj = paginator.get_page(page_number)
        professionals = page_obj.object_list

    displayed_professional = professionals[0] if professionals else None
    companies = (
        displayed_professional.companies.order_by("name", "pk")
        if displayed_professional is not None
        else Company.objects.none()
    )
    available_companies = (
        Company.objects.exclude(professionals=displayed_professional).order_by("name", "pk")
        if displayed_professional is not None
        else Company.objects.none()
    )
    referrals = (
        displayed_professional.referrals.order_by("name", "pk")
        if displayed_professional is not None
        else Professional.objects.none()
    )
    available_referrals = (
        Professional.objects.exclude(pk=displayed_professional.pk)
        .exclude(pk__in=referrals.values("pk"))
        .order_by("name", "pk")
        if displayed_professional is not None
        else Professional.objects.none()
    )
    referred_by = (
        displayed_professional.referred_by.order_by("name", "pk")
        if displayed_professional is not None
        else Professional.objects.none()
    )
    available_referrers = (
        Professional.objects.exclude(pk=displayed_professional.pk)
        .exclude(pk__in=referred_by.values("pk"))
        .order_by("name", "pk")
        if displayed_professional is not None
        else Professional.objects.none()
    )
    invitations = (
        Connect.objects.filter(
            professional=displayed_professional,
            invite_date__isnull=False,
        ).order_by("-invite_date", "-pk")
        if displayed_professional is not None
        else Connect.objects.none()
    )
    connection_notes = []
    if displayed_professional is not None:
        for connection in Connect.objects.filter(
            professional=displayed_professional,
        ).only("meeting_at", "invite_date", "notes"):
            notes = connection.notes.strip()
            if not notes:
                continue

            if connection.meeting_at is not None:
                connection_date = connection.meeting_at
                date_heading = timezone.localtime(connection_date).strftime("%Y-%m-%d %H:%M")
            elif connection.invite_date is not None:
                connection_date = datetime.combine(
                    connection.invite_date,
                    datetime.min.time(),
                    tzinfo=UTC,
                )
                date_heading = connection.invite_date.strftime("%Y-%m-%d")
            else:
                connection_date = datetime.min.replace(tzinfo=UTC)
                date_heading = "No connection date"

            connection_notes.append(
                {
                    "connection_date": connection_date,
                    "date_heading": date_heading,
                    "notes": notes,
                }
            )
        connection_notes.sort(key=lambda note: note["connection_date"], reverse=True)
    directions_by_meeting = (
        Direction.objects.filter(connect__professional=displayed_professional)
        .select_related("connect")
        .order_by(F("connect__meeting_at").desc(nulls_last=True), "pk")
        if displayed_professional is not None
        else Direction.objects.none()
    )
    unresolved_directions = [
        direction for direction in directions_by_meeting if not direction.resolved
    ]
    resolved_directions = [
        direction for direction in directions_by_meeting if direction.resolved
    ]
    current_page = page_obj.number if page_obj is not None else 1
    redirect_params = f"?page={current_page}"
    if selected_professional_id:
        redirect_params += f"&professional_id={selected_professional_id}"
    show_add_modal = False
    show_add_company_modal = False
    show_add_referral_modal = False
    show_add_referrer_modal = False
    show_edit_modal_id = None
    show_edit_invitation_id = None
    show_add_connection_modal = False
    invited_professional_id = request.GET.get("invited_professional", "").strip()
    invited_professional_name = (
        Professional.objects.filter(pk=invited_professional_id)
        .values_list("name", flat=True)
        .first()
        if invited_professional_id
        else None
    )
    invited_professional_first_name = (
        invited_professional_name.split(maxsplit=1)[0]
        if invited_professional_name
        else None
    )
    submitted_edit_form = None
    submitted_edit_professional_id = None
    submitted_invitation_form = None
    submitted_invitation_id = None
    connection_conflict_message = None

    if request.method == "POST":
        new_form = ProfessionalForm(request.POST, prefix="new")
        new_company_form = CompanyForm(request.POST, prefix="new-company")
        new_referral_form = ProfessionalForm(request.POST, prefix="new-referral")
        new_referrer_form = ProfessionalForm(request.POST, prefix="new-referrer")
        new_connection_form = ProfessionalConnectForm(
            request.POST,
            prefix="new-connection",
            require_invite_date=True,
        )
        add_professional_requested = "add_professional" in request.POST
        invite_professional_id = request.POST.get("invite_professional", "").strip()
        pass_professional_id = request.POST.get("pass_professional", "").strip()
        save_professional_id = request.POST.get("save_professional", "").strip()
        delete_professional_id = request.POST.get("delete_professional", "").strip()
        add_company_professional_id = request.POST.get("add_company", "").strip()
        add_new_company_professional_id = request.POST.get("add_new_company", "").strip()
        remove_company_professional_id = request.POST.get("remove_company", "").strip()
        add_referral_professional_id = request.POST.get("add_referral", "").strip()
        add_new_referral_professional_id = request.POST.get(
            "add_new_referral", ""
        ).strip()
        referral_id = request.POST.get("referral_id", "").strip()
        add_referrer_professional_id = request.POST.get("add_referrer", "").strip()
        add_new_referrer_professional_id = request.POST.get(
            "add_new_referrer", ""
        ).strip()
        referrer_id = request.POST.get("referrer_id", "").strip()
        company_id = request.POST.get("company_id", "").strip()
        save_invitation_id = request.POST.get("save_invitation", "").strip()
        delete_invitation_id = request.POST.get("delete_invitation", "").strip()
        update_direction_id = request.POST.get("update_direction", "").strip()
        add_connection_professional_id = request.POST.get("add_connection", "").strip()

        if add_professional_requested:
            if new_form.is_valid():
                professional = new_form.save()
                return redirect(
                    f"{request.path}?page={current_page}&professional_id={professional.pk}"
                )
            show_add_modal = True
        elif add_company_professional_id:
            professional = Professional.objects.filter(pk=add_company_professional_id).first()
            company = Company.objects.filter(pk=company_id).first()
            if professional is not None and company is not None:
                professional.companies.add(company)
            return redirect(f"{request.path}{redirect_params}")
        elif add_new_company_professional_id:
            professional = Professional.objects.filter(
                pk=add_new_company_professional_id
            ).first()
            if professional is not None and new_company_form.is_valid():
                company = new_company_form.save()
                create_company_search_paths(company)
                professional.companies.add(company)
                return redirect(f"{request.path}{redirect_params}")
            show_add_company_modal = True
        elif remove_company_professional_id:
            professional = Professional.objects.filter(
                pk=remove_company_professional_id
            ).first()
            company = Company.objects.filter(pk=company_id).first()
            if professional is not None and company is not None:
                professional.companies.remove(company)
            return redirect(f"{request.path}{redirect_params}")
        elif add_referral_professional_id:
            professional = Professional.objects.filter(pk=add_referral_professional_id).first()
            referral = Professional.objects.filter(pk=referral_id).first()
            if professional is not None and referral is not None and professional != referral:
                professional.referrals.add(referral)
            return redirect(f"{request.path}{redirect_params}")
        elif add_new_referral_professional_id:
            professional = Professional.objects.filter(
                pk=add_new_referral_professional_id
            ).first()
            if professional is not None and new_referral_form.is_valid():
                referral = new_referral_form.save()
                professional.referrals.add(referral)
                return redirect(f"{request.path}{redirect_params}")
            show_add_referral_modal = True
        elif add_referrer_professional_id:
            professional = Professional.objects.filter(pk=add_referrer_professional_id).first()
            referrer = Professional.objects.filter(pk=referrer_id).first()
            if professional is not None and referrer is not None and professional != referrer:
                referrer.referrals.add(professional)
            return redirect(f"{request.path}{redirect_params}")
        elif add_new_referrer_professional_id:
            professional = Professional.objects.filter(
                pk=add_new_referrer_professional_id
            ).first()
            if professional is not None and new_referrer_form.is_valid():
                referrer = new_referrer_form.save()
                referrer.referrals.add(professional)
                return redirect(f"{request.path}{redirect_params}")
            show_add_referrer_modal = True
        elif update_direction_id:
            Direction.objects.filter(
                pk=update_direction_id,
                connect__professional=displayed_professional,
            ).update(resolved="direction_resolved" in request.POST)
            return redirect(f"{request.path}{redirect_params}")
        elif pass_professional_id:
            professional = Professional.objects.filter(pk=pass_professional_id).first()
            if professional is not None:
                with transaction.atomic():
                    Connect.objects.create(
                        professional=professional,
                        invite_date=timezone.localdate(),
                        description=f"Passed on {professional.name}",
                    )
                    professional.delete()
            return redirect(f"{request.path}{redirect_params}")
        elif add_connection_professional_id:
            professional = Professional.objects.filter(
                pk=add_connection_professional_id
            ).first()
            if professional is not None and new_connection_form.is_valid():
                connection = new_connection_form.save(commit=False)
                connection.professional = professional
                connection.description = f"Ian x {professional.name}"
                try:
                    connection.save()
                except ValidationError as error:
                    conflict_message = _meeting_conflict_message(
                        error.message_dict.get("meeting_at", error.messages)
                    )
                    if conflict_message:
                        messages.error(request, conflict_message)
                        connection_conflict_message = conflict_message
                        new_connection_form = ProfessionalConnectForm(
                            prefix="new-connection",
                            require_invite_date=True,
                        )
                        show_add_connection_modal = True
                    else:
                        raise
                else:
                    _sync_connection_after_save(connection)
                    return redirect(f"{request.path}{redirect_params}")
            conflict_message = _meeting_conflict_message(
                new_connection_form.errors.get("meeting_at", [])
            )
            if conflict_message:
                messages.error(request, conflict_message)
                connection_conflict_message = conflict_message
                new_connection_form = ProfessionalConnectForm(
                    prefix="new-connection",
                    require_invite_date=True,
                )
            show_add_connection_modal = True
        elif delete_invitation_id:
            invitation = Connect.objects.filter(
                pk=delete_invitation_id,
                professional=displayed_professional,
                invite_date__isnull=False,
            ).first()
            if invitation is not None:
                _delete_connection_with_google_event(invitation)
            return redirect(f"{request.path}{redirect_params}")
        elif save_invitation_id:
            invitation = Connect.objects.filter(
                pk=save_invitation_id,
                professional=displayed_professional,
                invite_date__isnull=False,
            ).first()
            if invitation is not None:
                submitted_invitation_id = invitation.pk
                submitted_invitation_form = ProfessionalConnectForm(
                    request.POST,
                    instance=invitation,
                    prefix=f"invitation-{invitation.pk}",
                )
                if submitted_invitation_form.is_valid():
                    try:
                        saved_connection = submitted_invitation_form.save()
                    except ValidationError as error:
                        conflict_message = _meeting_conflict_message(
                            error.message_dict.get("meeting_at", error.messages)
                        )
                        if conflict_message:
                            messages.error(request, conflict_message)
                            connection_conflict_message = conflict_message
                            invitation.refresh_from_db()
                            submitted_invitation_form = ProfessionalConnectForm(
                                instance=invitation,
                                prefix=f"invitation-{invitation.pk}",
                            )
                            show_edit_invitation_id = invitation.pk
                        else:
                            raise
                    else:
                        if _sync_connection_after_save(saved_connection):
                            messages.success(
                                request,
                                "Connection saved and synchronized to Google Calendar.",
                            )
                        else:
                            messages.warning(
                                request,
                                "Connection saved, but Google Calendar sync failed.",
                            )
                        return redirect(f"{request.path}{redirect_params}")
                else:
                    conflict_message = _meeting_conflict_message(
                        submitted_invitation_form.errors.get("meeting_at", [])
                    )
                    if conflict_message:
                        messages.error(request, conflict_message)
                        connection_conflict_message = conflict_message
                        invitation.refresh_from_db()
                        submitted_invitation_form = ProfessionalConnectForm(
                            instance=invitation,
                            prefix=f"invitation-{invitation.pk}",
                        )
                show_edit_invitation_id = invitation.pk
        elif invite_professional_id:
            professional = Professional.objects.filter(pk=invite_professional_id).first()
            if professional is not None:
                Connect.objects.create(
                    professional=professional,
                    invite_date=timezone.localdate(),
                    description=f"Ian x {professional.name}",
                )
                return redirect(
                    f"{request.path}{redirect_params}"
                    f"&invited_professional={professional.pk}"
                )
            return redirect(f"{request.path}{redirect_params}")
        elif delete_professional_id:
            Professional.objects.filter(pk=delete_professional_id).delete()
            return redirect(f"{request.path}{redirect_params}")
        elif save_professional_id:
            professional = Professional.objects.filter(pk=save_professional_id).first()
            if professional is not None:
                submitted_edit_professional_id = professional.pk
                submitted_edit_form = ProfessionalForm(
                    request.POST,
                    instance=professional,
                    prefix=f"edit-{professional.pk}",
                )
                if submitted_edit_form.is_valid():
                    submitted_edit_form.save()
                    return redirect(f"{request.path}{redirect_params}")
                show_edit_modal_id = professional.pk
    else:
        new_form = ProfessionalForm(prefix="new")
        new_company_form = CompanyForm(prefix="new-company")
        new_referral_form = ProfessionalForm(prefix="new-referral")
        new_referrer_form = ProfessionalForm(prefix="new-referrer")
        new_connection_form = ProfessionalConnectForm(
            prefix="new-connection",
            require_invite_date=True,
        )

    for professional in professionals:
        professional.edit_form = (
            submitted_edit_form
            if professional.pk == submitted_edit_professional_id
            else ProfessionalForm(instance=professional, prefix=f"edit-{professional.pk}")
        )
    for invitation in invitations:
        invitation.edit_form = (
            submitted_invitation_form
            if invitation.pk == submitted_invitation_id
            else ProfessionalConnectForm(
                instance=invitation,
                prefix=f"invitation-{invitation.pk}",
            )
        )

    return render(
        request,
        "app/professional_formset.html",
        {
            "new_form": new_form,
            "new_company_form": new_company_form,
            "new_referral_form": new_referral_form,
            "new_referrer_form": new_referrer_form,
            "new_connection_form": new_connection_form,
            "page_obj": page_obj,
            "professionals": professionals,
            "displayed_professional": displayed_professional,
            "companies": companies,
            "available_companies": available_companies,
            "referrals": referrals,
            "available_referrals": available_referrals,
            "referred_by": referred_by,
            "available_referrers": available_referrers,
            "invitations": invitations,
            "connection_notes": connection_notes,
            "unresolved_directions": unresolved_directions,
            "resolved_directions": resolved_directions,
            "all_professionals": searchable_professionals,
            "selected_professional": selected_professional,
            "selected_professional_id": selected_professional_id,
            "is_filtered": is_filtered,
            "current_page": current_page,
            "show_add_modal": show_add_modal,
            "show_add_company_modal": show_add_company_modal,
            "show_add_referral_modal": show_add_referral_modal,
            "show_add_referrer_modal": show_add_referrer_modal,
            "show_edit_modal_id": show_edit_modal_id,
            "show_edit_invitation_id": show_edit_invitation_id,
            "show_add_connection_modal": show_add_connection_modal,
            "connection_conflict_message": connection_conflict_message,
            "invited_professional_name": invited_professional_name,
            "invited_professional_first_name": invited_professional_first_name,
        },
    )


def companies_view(request: Any) -> Any:
    """Executes this callable."""
    show_add_modal = False
    show_edit_company_id = None
    submitted_edit_form = None
    submitted_edit_company_id = None
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    companies_queryset = Company.objects.all()
    all_companies = _sort_by_success_probability(list(companies_queryset))
    selected_company_id = request.GET.get("company_id", "").strip()
    searched_company = None
    if selected_company_id:
        searched_company = next(
            (
                company
                for company in all_companies
                if str(company.pk) == selected_company_id
            ),
            None,
        )
        if searched_company is not None:
            page_number = all_companies.index(searched_company) + 1

    paginator = Paginator(all_companies, 1)
    page_obj = paginator.get_page(page_number)
    companies = list(page_obj.object_list)
    selected_company = companies[0] if companies else None
    company_search_paths = _search_paths_with_success_probability(selected_company)
    show_edit_company_search_path_id = None
    submitted_company_search_path_form = None
    redirect_url = f"{reverse('companies')}?page={page_obj.number}"

    if request.method == "POST":
        new_company_form = CompanyForm(request.POST, prefix="new-company")
        save_company_id = request.POST.get("save_company", "").strip()
        delete_company_id = request.POST.get("delete_company", "").strip()
        save_company_search_path_id = request.POST.get(
            "save_company_search_path",
            "",
        ).strip()
        if save_company_search_path_id:
            company_search_path = get_object_or_404(
                SearchPath,
                pk=save_company_search_path_id,
                company=selected_company,
            )
            submitted_company_search_path_form = SearchPathForm(
                request.POST,
                instance=company_search_path,
                prefix=f"company-search-path-{company_search_path.pk}",
            )
            if submitted_company_search_path_form.is_valid():
                submitted_company_search_path_form.save()
                return redirect(redirect_url)
            show_edit_company_search_path_id = company_search_path.pk
            new_company_form = CompanyForm(prefix="new-company")
        elif "add_company" in request.POST:
            if new_company_form.is_valid():
                company = new_company_form.save()
                create_company_search_paths(company)
                return redirect(redirect_url)
            show_add_modal = True
        elif delete_company_id:
            Company.objects.filter(pk=delete_company_id).delete()
            return redirect(redirect_url)
        elif save_company_id:
            company = Company.objects.filter(pk=save_company_id).first()
            if company is not None:
                submitted_edit_company_id = company.pk
                submitted_edit_form = CompanyForm(
                    request.POST,
                    instance=company,
                    prefix=f"edit-company-{company.pk}",
                )
                if submitted_edit_form.is_valid():
                    submitted_edit_form.save()
                    return redirect(redirect_url)
                show_edit_company_id = company.pk
    else:
        new_company_form = CompanyForm(prefix="new-company")

    for company in companies:
        company.edit_form = (
            submitted_edit_form
            if company.pk == submitted_edit_company_id
            else CompanyForm(instance=company, prefix=f"edit-company-{company.pk}")
        )
    company_search_path_forms = []
    for company_search_path in company_search_paths:
        search_path_form = (
            submitted_company_search_path_form
            if (
                submitted_company_search_path_form is not None
                and submitted_company_search_path_form.instance.pk
                == company_search_path.pk
            )
            else SearchPathForm(
                instance=company_search_path,
                prefix=f"company-search-path-{company_search_path.pk}",
            )
        )
        company_search_path_forms.append((company_search_path, search_path_form))

    return render(
        request,
        "app/companies.html",
        {
            "companies": companies,
            "page_obj": page_obj,
            "new_company_form": new_company_form,
            "show_add_modal": show_add_modal,
            "show_edit_company_id": show_edit_company_id,
            "selected_company": selected_company,
            "all_companies": all_companies,
            "searched_company": searched_company,
            "company_search_paths": company_search_paths,
            "company_search_path_forms": company_search_path_forms,
            "show_edit_company_search_path_id": show_edit_company_search_path_id,
        },
    )


def search_terms_view(request: Any) -> Any:
    """Executes this callable."""
    show_add_modal = False
    show_edit_search_term_id = None
    submitted_edit_form = None
    submitted_edit_search_term_id = None
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    search_terms_queryset = SearchTerm.objects.all()
    all_search_terms = _sort_by_success_probability(list(search_terms_queryset))
    selected_search_term_id = request.GET.get("search_term_id", "").strip()
    searched_search_term = None
    if selected_search_term_id:
        searched_search_term = next(
            (
                search_term
                for search_term in all_search_terms
                if str(search_term.pk) == selected_search_term_id
            ),
            None,
        )
        if searched_search_term is not None:
            page_number = all_search_terms.index(searched_search_term) + 1
    paginator = Paginator(all_search_terms, 1)
    page_obj = paginator.get_page(page_number)
    search_terms = list(page_obj.object_list)
    selected_search_term = search_terms[0] if search_terms else None
    search_term_search_paths = _search_paths_with_success_probability(
        selected_search_term
    )
    show_edit_search_term_search_path_id = None
    submitted_search_path_form = None
    redirect_url = f"{reverse('search_terms')}?page={page_obj.number}"

    if request.method == "POST":
        new_search_term_form = SearchTermForm(request.POST, prefix="new-search-term")
        save_search_term_id = request.POST.get("save_search_term", "").strip()
        delete_search_term_id = request.POST.get("delete_search_term", "").strip()
        save_search_term_search_path_id = request.POST.get(
            "save_search_term_search_path",
            "",
        ).strip()
        if "add_search_term" in request.POST:
            if new_search_term_form.is_valid():
                with transaction.atomic():
                    search_term = new_search_term_form.save()
                    create_search_term_search_paths(search_term)
                return redirect(redirect_url)
            show_add_modal = True
        elif delete_search_term_id:
            SearchTerm.objects.filter(pk=delete_search_term_id).delete()
            return redirect(redirect_url)
        elif save_search_term_search_path_id:
            search_path = get_object_or_404(
                SearchPath,
                pk=save_search_term_search_path_id,
                search_term=selected_search_term,
            )
            submitted_search_path_form = SearchPathForm(
                request.POST,
                instance=search_path,
                prefix=f"search-term-search-path-{search_path.pk}",
            )
            if submitted_search_path_form.is_valid():
                submitted_search_path_form.save()
                return redirect(redirect_url)
            show_edit_search_term_search_path_id = search_path.pk
            new_search_term_form = SearchTermForm(prefix="new-search-term")
        elif save_search_term_id:
            search_term = SearchTerm.objects.filter(pk=save_search_term_id).first()
            if search_term is not None:
                submitted_edit_search_term_id = search_term.pk
                submitted_edit_form = SearchTermForm(
                    request.POST,
                    instance=search_term,
                    prefix=f"edit-search-term-{search_term.pk}",
                )
                if submitted_edit_form.is_valid():
                    submitted_edit_form.save()
                    return redirect(redirect_url)
                show_edit_search_term_id = search_term.pk
    else:
        new_search_term_form = SearchTermForm(prefix="new-search-term")

    for search_term in search_terms:
        search_term.edit_form = (
            submitted_edit_form
            if search_term.pk == submitted_edit_search_term_id
            else SearchTermForm(
                instance=search_term,
                prefix=f"edit-search-term-{search_term.pk}",
            )
        )
    search_term_search_path_forms = []
    for search_path in search_term_search_paths:
        search_path_form = (
            submitted_search_path_form
            if (
                submitted_search_path_form is not None
                and submitted_search_path_form.instance.pk == search_path.pk
            )
            else SearchPathForm(
                instance=search_path,
                prefix=f"search-term-search-path-{search_path.pk}",
            )
        )
        search_term_search_path_forms.append((search_path, search_path_form))

    return render(
        request,
        "app/search_terms.html",
        {
            "search_terms": search_terms,
            "page_obj": page_obj,
            "selected_search_term": selected_search_term,
            "all_search_terms": all_search_terms,
            "searched_search_term": searched_search_term,
            "search_term_search_paths": search_term_search_paths,
            "search_term_search_path_forms": search_term_search_path_forms,
            "new_search_term_form": new_search_term_form,
            "show_add_modal": show_add_modal,
            "show_edit_search_term_id": show_edit_search_term_id,
            "show_edit_search_term_search_path_id": (
                show_edit_search_term_search_path_id
            ),
        },
    )


def job_postings_view(request: Any) -> Any:
    """Executes this callable."""
    new_job_posting_form = JobPostingCreateForm()
    edit_job_posting_form = JobPostingCreateForm(prefix="edit-posting")
    show_add_job_posting_modal = False
    show_edit_job_posting_id: int | None = None
    if request.method == "POST":
        job_posting_id = request.POST.get("job_posting_id", "").strip()
        action = request.POST.get("action", "").strip()
        if action == "create_posting":
            new_job_posting_form = JobPostingCreateForm(request.POST)
            if new_job_posting_form.is_valid():
                new_job_posting_form.save()
                messages.success(request, "Job posting created.")
                return redirect("job_postings")
            show_add_job_posting_modal = True
        elif action == "update_posting":
            job_posting = get_object_or_404(JobPosting, pk=job_posting_id)
            edit_job_posting_form = JobPostingCreateForm(
                request.POST,
                instance=job_posting,
                prefix="edit-posting",
            )
            if edit_job_posting_form.is_valid():
                edit_job_posting_form.save()
                messages.success(request, "Job posting updated.")
                return redirect("job_postings")
            show_edit_job_posting_id = job_posting.pk
        elif action == "delete_posting":
            job_posting = get_object_or_404(JobPosting, pk=job_posting_id)
            job_posting.delete()
            messages.success(request, "Job posting deleted.")
            return redirect("job_postings")
        else:
            job_posting = JobPosting.objects.filter(pk=job_posting_id).first()

            if job_posting is not None and action == "mark_expired":
                job_posting.apply_to = False
                job_posting.expired = True
                job_posting.save(update_fields=["apply_to", "expired"])
            elif job_posting is not None and action == "unmark_expired":
                job_posting.expired = False
                job_posting.save(update_fields=["expired"])
            elif job_posting is not None and action == "create_application":
                application, created = Application.objects.get_or_create(
                    job_posting=job_posting
                )
                if created:
                    messages.success(request, "Application created.")
                else:
                    messages.info(
                        request,
                        "An application already exists for this job posting.",
                    )
            elif job_posting is not None and action == "evaluate_job_posting":
                try:
                    evaluation = evaluate_job_posting(job_posting)
                except JobEvaluationError as error:
                    messages.error(request, f"AI evaluation failed: {error}")
                else:
                    job_posting.ai_recommend_apply = evaluation.apply
                    job_posting.apply_to = evaluation.apply
                    job_posting.ai_explanation = evaluation.explanation
                    job_posting.save(
                        update_fields=[
                            "ai_recommend_apply",
                            "apply_to",
                            "ai_explanation",
                        ]
                    )
                    messages.success(request, "AI evaluation completed.")
            elif job_posting is not None and action == "update_apply_to":
                apply_to_value = request.POST.get("apply_to")
                if apply_to_value in {"true", "false", "unknown"}:
                    job_posting.apply_to = {
                        "true": True,
                        "false": False,
                        "unknown": None,
                    }[apply_to_value]
                    job_posting.save(update_fields=["apply_to"])

            return redirect("job_postings")

    # Keep decision and application-lifecycle states separate so a posting only
    # appears at the next actionable stage of the application workflow.
    job_postings = JobPosting.objects.select_related("application").order_by(
        "-created",
        "-pk",
    )
    return render(
        request,
        "app/job_postings.html",
        {
            "undecided_job_postings": job_postings.filter(apply_to__isnull=True),
            "apply_without_application_job_postings": job_postings.filter(
                apply_to=True,
                application__isnull=True,
            ),
            "apply_in_progress_job_postings": job_postings.filter(
                apply_to=True,
                application__isnull=False,
                application__submitted__isnull=True,
                application__stop_reason="",
            ),
            "applied_job_postings": job_postings.filter(
                apply_to=True,
                application__submitted__isnull=False,
            ),
            "do_not_apply_job_postings": job_postings.filter(apply_to=False),
            "new_job_posting_form": new_job_posting_form,
            "edit_job_posting_form": edit_job_posting_form,
            "show_add_job_posting_modal": show_add_job_posting_modal,
            "show_edit_job_posting_id": show_edit_job_posting_id,
        },
    )


def emails_view(request: Any) -> Any:
    """Executes this callable."""
    page_token = _normalized_gmail_page_token(request.GET.get("page_token"))
    if request.method == "POST" and request.POST.get("action") == "undo_email_assignment":
        page_token = _normalized_gmail_page_token(request.POST.get("page_token")) or page_token
        message_id = request.POST.get("gmail_message_id", "").strip()
        redirect_url = reverse("emails")
        if page_token:
            redirect_url = f"{redirect_url}?{urlencode({'page_token': page_token})}"

        application_email = ApplicationEmail.objects.filter(gmail_message_id=message_id).first()
        if application_email is None:
            messages.error(request, "This email is no longer assigned to an application.")
        else:
            application_email.delete()
            messages.success(request, "Email assignment undone.")
        return redirect(redirect_url)

    if request.method == "POST" and request.POST.get("action") == "assign_email":
        page_token = _normalized_gmail_page_token(request.POST.get("page_token")) or page_token
        message_id = request.POST.get("gmail_message_id", "").strip()
        application = get_object_or_404(
            Application.objects.select_related("company", "job_posting"),
            pk=request.POST.get("application_id"),
        )
        email_type_form = ApplicationEmailTypeForm(request.POST)
        redirect_url = reverse("emails")
        if page_token:
            redirect_url = f"{redirect_url}?{urlencode({'page_token': page_token})}"

        if not message_id or not email_type_form.is_valid():
            messages.error(request, "Choose a valid email classification before assigning.")
            return redirect(redirect_url)

        try:
            gmail_email = get_email(message_id)
        except (GmailError, GoogleAuthError) as error:
            messages.error(request, f"Unable to retrieve the Gmail message: {error}")
            return redirect(redirect_url)

        sender = _normalized_email_address(gmail_email.get("sender"))
        if not sender:
            messages.error(request, "The Gmail message does not include a sender address.")
            return redirect(redirect_url)

        application_email, created = ApplicationEmail.objects.get_or_create(
            gmail_message_id=gmail_email["message_id"],
            defaults={
                "application": application,
                "gmail_thread_id": gmail_email.get("thread_id", ""),
                "email_type": email_type_form.cleaned_data["email_type"],
                "subject": gmail_email.get("subject", "")[:500],
                "sender": sender,
                "recipients": gmail_email.get("recipients", ""),
                "received_at": _email_received_at(gmail_email),
                "body": gmail_email.get("plain_text_body")
                or gmail_email.get("html_body", ""),
                "html_body": gmail_email.get("html_body", ""),
            },
        )
        if not created:
            messages.warning(
                request,
                "This Gmail message is already assigned to "
                f"{application_email.application.job_posting.title}.",
            )
            return redirect(redirect_url)

        label_names = [f"Career/Types/{application_email.get_email_type_display()}"]
        if application.company_id:
            label_names.insert(0, f"Career/Companies/{application.company.name}")
        try:
            apply_labels_and_archive(
                application_email.gmail_message_id,
                [get_or_create_label(label_name) for label_name in label_names],
            )
        except (GmailError, GoogleAuthError) as error:
            messages.warning(
                request,
                "Email was assigned, but Gmail labels could not be applied and the message "
                "could not be archived: "
                f"{error}",
            )
        else:
            messages.success(request, "Email assigned to the application and archived in Gmail.")
        return redirect(redirect_url)

    inbox_emails = []
    next_page_token = None
    try:
        gmail_result = search_emails(
            query="in:inbox",
            max_results=GMAIL_INBOX_PAGE_SIZE,
            page_token=page_token,
        )
        message_ids = [message["message_id"] for message in gmail_result["messages"]]
        assigned_emails = {
            email.gmail_message_id: email
            for email in ApplicationEmail.objects.select_related("application__job_posting").filter(
                gmail_message_id__in=message_ids
            )
        }
        for message_id in message_ids:
            try:
                gmail_email = get_email(message_id)
            except GmailError:
                continue
            plain_text_body = gmail_email.get("plain_text_body", "")
            html_body = gmail_email.get("html_body", "")
            body = plain_text_body or html_body
            sender_name, sender_email = parseaddr(gmail_email.get("sender", ""))
            inbox_emails.append(
                {
                    "message_id": gmail_email["message_id"],
                    "sender": gmail_email.get("sender", ""),
                    "sender_name": sender_name,
                    "sender_email": sender_email,
                    "subject": gmail_email.get("subject", "") or "(No subject)",
                    "received_at": _email_received_at(gmail_email),
                    "preview": re.sub(r"\s+", " ", body).strip()[:100],
                    "body": body,
                    "html_body": html_body,
                    "assigned_email": assigned_emails.get(gmail_email["message_id"]),
                }
            )
        inbox_emails.sort(key=lambda email: email["received_at"], reverse=True)
        next_page_token = gmail_result.get("next_page_token")
    except (GmailError, GoogleAuthError) as error:
        messages.error(request, f"Unable to retrieve the Gmail inbox: {error}")

    return render(
        request,
        "app/emails.html",
        {
            "inbox_emails": inbox_emails,
            "next_page_token": next_page_token,
            "page_token": page_token,
            "email_type_choices": ApplicationEmail.EmailType.choices,
        },
    )


@require_http_methods(["GET"])
def email_application_options_view(request: Any, message_id: Any) -> Any:
    """Executes this callable."""
    assigned_email = (
        ApplicationEmail.objects.select_related("application__company", "application__job_posting")
        .filter(gmail_message_id=message_id)
        .first()
    )
    if assigned_email is not None:
        return JsonResponse(
            {
                "assigned_application": {
                    "id": assigned_email.application_id,
                    "title": assigned_email.application.job_posting.title,
                    "company": (
                        assigned_email.application.company.name
                        if assigned_email.application.company_id
                        else assigned_email.application.job_posting.company_name
                    ),
                }
            }
        )

    try:
        gmail_email = get_email(message_id)
    except (GmailError, GoogleAuthError) as error:
        return JsonResponse({"error": str(error)}, status=502)
    sender = _normalized_email_address(gmail_email.get("sender"))
    applications = _applications_for_sender(sender)
    return JsonResponse(
        {
            "assigned_application": None,
            "applications": [
                {
                    "id": application.pk,
                    "title": application.job_posting.title,
                    "company": (
                        application.company.name
                        if application.company_id
                        else application.job_posting.company_name
                    ),
                    "created": str(
                        timezone.localtime(application.created, USER_TIMEZONE).date()
                    ),
                    "sender_match": application.sender_matches,
                }
                for application in applications
            ],
        }
    )


def job_applications_view(request: Any) -> Any:
    """Executes this callable."""
    companies = Company.objects.annotate(
        last_applied_submitted=Max("applications__submitted")
    )
    applications = Application.objects.select_related("job_posting").prefetch_related(
        Prefetch("company", queryset=companies),
        Prefetch(
            "emails",
            queryset=ApplicationEmail.objects.order_by("-received_at", "-pk"),
            to_attr="_latest_application_emails",
        ),
    )
    applied_applications = applications.filter(
        submitted__isnull=False,
        stop_reason="",
    ).order_by("-submitted", "-pk")
    to_apply_applications = applications.filter(
        submitted__isnull=True,
        stop_reason="",
    ).order_by("-created", "-pk")
    return render(
        request,
        "app/job_applications.html",
        {
            "to_apply_applications": to_apply_applications,
            "to_apply_application_groups": (
                (
                    "To Apply (No Company Saved)",
                    to_apply_applications.filter(company__isnull=True),
                ),
                (
                    "To Apply (Company Saved)",
                    to_apply_applications.filter(company__isnull=False),
                ),
            ),
            "applied_applications": applied_applications,
            "applied_application_groups": (
                (
                    "Applied (In Process)",
                    applied_applications.filter(outcome=Application.Outcome.IN_PROCESS),
                ),
                (
                    "Applied (Accepted)",
                    applied_applications.filter(outcome=Application.Outcome.ACCEPTED),
                ),
                (
                    "Applied (Rejected)",
                    applied_applications.filter(outcome=Application.Outcome.REJECTED),
                ),
            ),
            "stopped_applications": applications.exclude(
                stop_reason=""
            ).order_by("-created", "-pk"),
        },
    )


@xframe_options_sameorigin
def companies_applied_view(request: Any) -> Any:
    """Render submitted-application companies with user-selected table sorting."""
    sort_field = request.GET.get("sort", "last_applied")
    sort_direction = request.GET.get("direction", "desc")
    ordering_by_sort = {
        ("name", "asc"): ("name", "pk"),
        ("name", "desc"): ("-name", "-pk"),
        ("last_applied", "asc"): ("last_applied_at", "name", "pk"),
        ("last_applied", "desc"): ("-last_applied_at", "name", "pk"),
    }
    if (sort_field, sort_direction) not in ordering_by_sort:
        sort_field, sort_direction = "last_applied", "desc"
    ordering = ordering_by_sort[(sort_field, sort_direction)]
    companies = list(
        Company.objects.filter(applications__submitted__isnull=False)
        .annotate(last_applied_at=Max("applications__submitted"))
        .order_by(*ordering)
    )
    companies_copy_payload = "\n".join(
        f"{company.name}: {company.website}"
        if company.website
        else company.name
        for company in companies
    )
    return render(
        request,
        "app/companies_applied.html",
        {
            "companies": companies,
            "companies_copy_payload": companies_copy_payload,
            "sort_field": sort_field,
            "sort_direction": sort_direction,
        },
    )


def application_details_view(request: Any) -> Any:
    """Executes this callable."""
    application = get_object_or_404(
        Application.objects.select_related("company", "job_posting"),
        pk=request.GET.get("application_id"),
    )
    show_submit_modal = False
    initial_submitted_date = application.submitted or timezone.localdate(
        timezone=USER_TIMEZONE
    )
    submitted_form = ApplicationSubmittedForm(
        initial={"submitted_date": initial_submitted_date}
    )
    cover_letter_form = ApplicationCoverLetterForm(instance=application)
    application_progress_form = ApplicationProgressForm(instance=application)
    application_company_form = ApplicationCompanyForm(instance=application)
    new_company_form = CompanyForm(prefix="new-company")
    interview_session_form = InterviewPracticeSessionForm(application=application)
    show_interview_session_modal = False
    show_new_company_modal = False
    show_outcome_modal = False
    show_stop_reason_modal = False
    details_url = f"{reverse('application_details')}?application_id={application.pk}"
    if request.method == "POST":
        if "add_new_company" in request.POST:
            new_company_form = CompanyForm(request.POST, prefix="new-company")
            if new_company_form.is_valid():
                with transaction.atomic():
                    company = new_company_form.save()
                    create_company_search_paths(company)
                    application.company = company
                    application.save(update_fields=["company"])
                messages.success(request, "Company created and attached to the application.")
                return redirect(details_url)
            show_new_company_modal = True
        elif (
            "add_existing_company" in request.POST
            or "save_application_company" in request.POST
        ):
            application_company_form = ApplicationCompanyForm(
                request.POST,
                instance=application,
            )
            if application_company_form.is_valid():
                application_company_form.save()
                messages.success(request, "Company attached to the application.")
                return redirect(details_url)
        elif "save_stop_reason" in request.POST:
            stop_reason = request.POST.get("stop_reason", "")
            valid_stop_reasons = {
                value for value, _ in Application.StopReason.choices
            }
            if stop_reason in valid_stop_reasons:
                application.stop_reason = stop_reason
                application.save(update_fields=["stop_reason"])
                messages.success(request, "Stop reason saved.")
                return redirect(details_url)
            messages.error(request, "Choose a valid stop reason.")
            show_stop_reason_modal = True
        elif "save_submitted" in request.POST:
            submitted_form = ApplicationSubmittedForm(request.POST)
            if submitted_form.is_valid():
                submitted_date = submitted_form.cleaned_data["submitted_date"]
                application.submitted = submitted_date
                application.save(update_fields=["submitted"])
                return redirect(
                    f"{reverse('application_details')}?application_id={application.pk}"
                )
            show_submit_modal = True
        elif "save_cover_letter" in request.POST:
            cover_letter_form = ApplicationCoverLetterForm(
                request.POST,
                instance=application,
            )
            if cover_letter_form.is_valid():
                cover_letter_form.save()
                messages.success(request, "Cover letter saved.")
                return redirect(
                    f"{reverse('application_details')}?application_id={application.pk}"
                )
        elif (
            "save_application_progress" in request.POST
            or "save_application_outcome" in request.POST
        ):
            application_progress_form = ApplicationProgressForm(
                request.POST,
                instance=application,
            )
            if application_progress_form.is_valid():
                application_progress_form.save()
                messages.success(request, "Application outcome and stage saved.")
                return redirect(
                    f"{reverse('application_details')}?application_id={application.pk}"
                )
            show_outcome_modal = "save_application_outcome" in request.POST
        elif "start_interview_practice" in request.POST:
            interview_session_form = InterviewPracticeSessionForm(
                request.POST,
                application=application,
            )
            if interview_session_form.is_valid():
                interview_session = interview_session_form.save()
                interview_session.context_snapshot = build_interview_context(interview_session)
                interview_session.save(update_fields=["context_snapshot"])
                try:
                    start_interview(interview_session)
                except InterviewPracticeError as error:
                    messages.warning(
                        request,
                        "Interview session was created, but the opening question could not be generated: "
                        f"{error}",
                    )
                return redirect(
                    reverse("interview_practice_session", args=[interview_session.pk])
                )
            show_interview_session_modal = True
        elif "refresh_application_email_html" in request.POST:
            application_email = application.emails.filter(
                pk=request.POST.get("application_email_id")
            ).first()
            if application_email is None:
                messages.error(request, "The selected application email was not found.")
            else:
                try:
                    refreshed = refresh_application_email_html(application_email)
                except (GmailError, GoogleAuthError) as error:
                    messages.error(request, f"Unable to refresh the email HTML: {error}")
                else:
                    if refreshed:
                        messages.success(request, "Email HTML refreshed.")
                    else:
                        messages.warning(request, "Gmail did not provide an HTML version for this email.")
                return redirect(
                    f"{reverse('application_details')}?application_id={application.pk}"
                )
        elif "save_application_email_type" in request.POST:
            application_email = application.emails.filter(
                pk=request.POST.get("application_email_id")
            ).first()
            if application_email is None:
                messages.error(request, "The selected application email was not found.")
            else:
                email_type_form = ApplicationEmailTypeForm(
                    request.POST,
                    instance=application_email,
                )
                if email_type_form.is_valid():
                    email_type_form.save()
                    messages.success(request, "Email classification saved.")
                    return redirect(
                        f"{reverse('application_details')}?application_id={application.pk}"
                    )
                messages.error(request, "Choose a valid email classification.")

    email_threads_by_id = {}
    for application_email in application.emails.order_by("received_at", "pk"):
        thread_id = application_email.gmail_thread_id or f"standalone-{application_email.pk}"
        thread = email_threads_by_id.setdefault(
            thread_id,
            {
                "subject": application_email.subject or "(No subject)",
                "messages": [],
                "latest_message_date": application_email.received_at,
            },
        )
        if thread["subject"] == "(No subject)" and application_email.subject:
            thread["subject"] = application_email.subject
        thread["messages"].append(application_email)
        thread["latest_message_date"] = application_email.received_at
    application_email_threads = sorted(
        email_threads_by_id.values(),
        key=lambda thread: thread["latest_message_date"],
        reverse=True,
    )

    return render(
        request,
        "app/application_details.html",
        {
            "application": application,
            "submitted_form": submitted_form,
            "cover_letter_form": cover_letter_form,
            "application_progress_form": application_progress_form,
            "application_stage_choices": Application.Stage.choices,
            "application_stage_min": Application.Stage.SUBMITTED,
            "application_stage_max": Application.Stage.INTERVIEWED,
            "application_company_form": application_company_form,
            "new_company_form": new_company_form,
            "all_companies": Company.objects.order_by("name", "pk"),
            "company_last_applied_days": (
                application.company.last_applied_days
                if application.company_id
                else None
            ),
            "interview_session_form": interview_session_form,
            "show_interview_session_modal": show_interview_session_modal,
            "show_submit_modal": show_submit_modal,
            "show_new_company_modal": show_new_company_modal,
            "show_outcome_modal": show_outcome_modal,
            "show_stop_reason_modal": show_stop_reason_modal,
            "stop_reason_choices": Application.StopReason.choices,
            "application_email_threads": application_email_threads,
            "email_type_choices": ApplicationEmail.EmailType.choices,
            "interview_practice_sessions": application.interview_practice_sessions.select_related(
                "interview_email"
            ).order_by("-created", "-pk"),
        },
    )


def _interview_message_payload(message: Any) -> dict[str, Any]:
    """Executes this callable."""
    return {
        "id": message.pk,
        "role": message.role,
        "role_display": message.get_role_display(),
        "content": message.content,
        "created": timezone.localtime(message.created, USER_TIMEZONE).isoformat(),
    }


def interview_practice_session_view(request: Any, session_id: Any) -> Any:
    """Executes this callable."""
    interview_session = get_object_or_404(
        InterviewPracticeSession.objects.select_related(
            "application__job_posting",
            "application__company",
            "interview_email",
        ),
        pk=session_id,
    )
    return render(
        request,
        "app/interview_practice_session.html",
        {
            "interview_session": interview_session,
            "interview_messages": interview_session.messages.all(),
        },
    )


@require_POST
def interview_practice_opening_view(request: Any, session_id: Any) -> Any:
    """Executes this callable."""
    interview_session = get_object_or_404(InterviewPracticeSession, pk=session_id)
    if interview_session.ended_at is not None:
        return JsonResponse({"error": "This interview session has ended."}, status=400)
    try:
        message = start_interview(interview_session)
    except InterviewPracticeError as error:
        return JsonResponse({"error": str(error)}, status=502)
    return JsonResponse({"assistant_message": _interview_message_payload(message)})


@require_POST
def interview_practice_message_view(request: Any, session_id: Any) -> Any:
    """Executes this callable."""
    interview_session = get_object_or_404(InterviewPracticeSession, pk=session_id)
    if interview_session.ended_at is not None:
        return JsonResponse({"error": "This interview session has ended."}, status=400)
    try:
        payload = json.loads(request.body)
    except (TypeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid request data."}, status=400)

    retry_message_id = payload.get("retry_user_message_id")
    if retry_message_id:
        user_message = interview_session.messages.filter(
            pk=retry_message_id,
            role=InterviewPracticeMessage.Role.USER,
        ).first()
        if user_message is None:
            return JsonResponse({"error": "The saved response was not found."}, status=404)
        assistant_message = interview_session.messages.filter(
            role=InterviewPracticeMessage.Role.ASSISTANT,
            pk__gt=user_message.pk,
        ).first()
        if assistant_message is not None:
            return JsonResponse(
                {
                    "user_message": _interview_message_payload(user_message),
                    "assistant_message": _interview_message_payload(assistant_message),
                }
            )
    else:
        content = payload.get("content", "")
        if not isinstance(content, str) or not content.strip():
            return JsonResponse({"error": "Enter an interview response before sending."}, status=400)
        if not interview_session.messages.filter(
            role=InterviewPracticeMessage.Role.ASSISTANT
        ).exists():
            return JsonResponse({"error": "Generate the opening question before responding."}, status=400)
        user_message = InterviewPracticeMessage.objects.create(
            session=interview_session,
            role=InterviewPracticeMessage.Role.USER,
            content=content.strip(),
        )

    try:
        assistant_content = generate_interviewer_response(interview_session)
    except InterviewPracticeError as error:
        return JsonResponse(
            {
                "error": str(error),
                "user_message": _interview_message_payload(user_message),
            },
            status=502,
        )
    assistant_message = InterviewPracticeMessage.objects.create(
        session=interview_session,
        role=InterviewPracticeMessage.Role.ASSISTANT,
        content=assistant_content,
    )
    return JsonResponse(
        {
            "user_message": _interview_message_payload(user_message),
            "assistant_message": _interview_message_payload(assistant_message),
        }
    )


@require_POST
def end_interview_practice_session_view(request: Any, session_id: Any) -> Any:
    """Executes this callable."""
    interview_session = get_object_or_404(InterviewPracticeSession, pk=session_id)
    if interview_session.ended_at is None:
        interview_session.ended_at = timezone.now()
        interview_session.save(update_fields=["ended_at"])
    if not interview_session.feedback:
        try:
            interview_session.feedback = generate_interview_feedback(interview_session)
            interview_session.save(update_fields=["feedback"])
            messages.success(request, "Interview session ended and feedback generated.")
        except InterviewPracticeError as error:
            messages.warning(
                request,
                "Interview session ended, but feedback could not be generated: " f"{error}",
            )
    return redirect(reverse("interview_practice_session", args=[interview_session.pk]))


@require_POST
def retry_interview_practice_feedback_view(request: Any, session_id: Any) -> Any:
    """Executes this callable."""
    interview_session = get_object_or_404(InterviewPracticeSession, pk=session_id)
    if interview_session.ended_at is None:
        messages.error(request, "End the interview session before requesting feedback.")
    elif interview_session.feedback:
        messages.info(request, "Feedback has already been generated.")
    else:
        try:
            interview_session.feedback = generate_interview_feedback(interview_session)
            interview_session.save(update_fields=["feedback"])
            messages.success(request, "Interview feedback generated.")
        except InterviewPracticeError as error:
            messages.error(request, f"Interview feedback could not be generated: {error}")
    return redirect(reverse("interview_practice_session", args=[interview_session.pk]))


@require_POST
def generate_application_cover_letter_view(request: Any, application_id: Any) -> Any:
    """Executes this callable."""
    application = get_object_or_404(
        Application.objects.select_related("job_posting"),
        pk=application_id,
    )
    try:
        cover_letter = generate_cover_letter(application)
    except CoverLetterError as error:
        messages.error(request, f"AI cover letter generation failed: {error}")
    else:
        application.cover_letter = cover_letter
        application.save(update_fields=["cover_letter"])
        messages.success(request, "AI cover letter generated.")
    return redirect(
        f"{reverse('application_details')}?application_id={application.pk}"
    )


@require_http_methods(["GET"])
def download_application_cover_letter_view(request: Any, application_id: Any) -> Any:
    """Executes this callable."""
    application = get_object_or_404(
        Application.objects.select_related("company", "job_posting"),
        pk=application_id,
    )
    if not application.cover_letter.strip():
        messages.error(request, "Generate or save a cover letter before downloading it.")
        return redirect(
            f"{reverse('application_details')}?application_id={application.pk}"
        )

    try:
        pdf_content = build_cover_letter_pdf(application)
    except CoverLetterPDFError as error:
        messages.error(request, f"Cover letter PDF download failed: {error}")
        return redirect(
            f"{reverse('application_details')}?application_id={application.pk}"
        )

    response = HttpResponse(pdf_content, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="{cover_letter_filename(application)}"'
    )
    return response


@require_POST
def update_job_posting_apply_to_view(request: Any, job_posting_id: Any) -> Any:
    """Executes this callable."""
    try:
        payload = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    apply_to = payload.get("apply_to")
    if not isinstance(apply_to, bool):
        return JsonResponse({"error": "apply_to must be true or false."}, status=400)

    updated = JobPosting.objects.filter(pk=job_posting_id).update(apply_to=apply_to)
    if not updated:
        return JsonResponse({"error": "Job posting not found."}, status=404)

    return JsonResponse({"apply_to": apply_to})


def job_search_view(request: Any) -> Any:
    """Executes this callable."""
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    search_text = (
        request.POST.get("search", "").strip()
        if request.method == "POST"
        else request.GET.get("search", "").strip()
    )
    recent_application_cutoff = timezone.now() - timedelta(days=30)
    last_observation_source = (
        SearchObservation.objects.filter(complete=True)
        .order_by("-created")
        .values_list("search_path__platform_id", "search_path__company_id")
        .first()
    )
    completed_observation_filter = Q(observations__complete=True) & ~Q(
        observations__job_posting__expired=True
    )
    successful_observation_filter = (
        completed_observation_filter
        & Q(observations__job_posting__isnull=False)
        & ~Q(observations__job_posting__apply_to=False)
        & (
            Q(observations__job_posting__application__isnull=True)
            | (
                Q(observations__job_posting__application__stop_reason="")
                & (
                    Q(
                        observations__job_posting__application__outcome__in=[
                            Application.Outcome.IN_PROCESS,
                            Application.Outcome.ACCEPTED,
                        ]
                    )
                    | Q(
                        observations__job_posting__application__outcome=Application.Outcome.REJECTED,
                        observations__job_posting__application__stage__in=[
                            Application.Stage.ASSESSED,
                            Application.Stage.INTERVIEWED,
                        ],
                    )
                )
            )
        )
    )
    latest_completed_observation = (
        SearchObservation.objects.filter(
            search_path_id=OuterRef("pk"),
            complete=True,
        )
        .order_by("-created")
    )
    search_paths_queryset = (
        SearchPath.objects
        .select_related("company", "platform", "search_term")
        .annotate(
            hide_has_recent_company_application=Exists(
                Application.objects.filter(
                    company_id=OuterRef("company_id"),
                    submitted__gte=recent_application_cutoff,
                )
            ),
            hide_latest_completed_observation_created=Subquery(
                latest_completed_observation.values("created")[:1],
            ),
            hide_latest_completed_observation_job_posting_id=Subquery(
                latest_completed_observation.values("job_posting_id")[:1],
            ),
            pending=Exists(
                SearchObservation.objects.filter(
                    search_path_id=OuterRef("pk"),
                    complete=False,
                )
            ),
            page_observation_count=Count(
                "observations",
                filter=completed_observation_filter,
            ),
            page_success_count=Count(
                "observations",
                filter=successful_observation_filter,
            ),
        )
    )

    all_search_paths = list(search_paths_queryset)
    last_observation_source_type = None
    if last_observation_source is not None:
        last_platform_id, last_company_id = last_observation_source
        if last_platform_id is not None:
            last_observation_source_type = "platform"
        elif last_company_id is not None:
            last_observation_source_type = "company"

    for search_path in all_search_paths:
        # SearchPath.hide remains the single visibility policy while these
        # attributes provide its related-record data without per-row queries.
        search_path._hide_latest_completed_observation_created = (
            search_path.hide_latest_completed_observation_created
        )
        search_path._hide_latest_completed_observation_job_posting_id = (
            search_path.hide_latest_completed_observation_job_posting_id
        )
        search_path._hide_has_recent_company_application = (
            search_path.hide_has_recent_company_application
        )
        search_path._hide_last_observation_source_type = (
            last_observation_source_type
        )
        search_path.page_success_probability = (
            search_path.page_success_count + 1
        ) / (search_path.page_observation_count + 2)
        search_path.page_alpha = (
            search_path.page_observation_count / search_path.page_success_probability
        )
    all_search_paths.sort(
        key=lambda search_path: (
            not search_path.pending,
            search_path.page_alpha,
            str(search_path).casefold(),
        )
    )
    visible_search_paths = [
        search_path for search_path in all_search_paths if not search_path.hide
    ]
    search_path_options = visible_search_paths
    if search_text:
        normalized_search_text = search_text.casefold()
        visible_search_paths = [
            search_path for search_path in visible_search_paths
            if normalized_search_text in str(search_path).casefold()
        ]

    paginator = Paginator(visible_search_paths, 1)
    page_obj = paginator.get_page(page_number)
    page_search_path_ids = [search_path.pk for search_path in page_obj.object_list]
    page_queryset = SearchPath.objects.filter(pk__in=page_search_path_ids).select_related(
        "company",
        "platform",
        "search_term",
    ).annotate(
        pending=Exists(
            SearchObservation.objects.filter(
                search_path_id=OuterRef("pk"),
                complete=False,
            )
        )
    )
    current_search_path_id = page_search_path_ids[0] if page_search_path_ids else None
    page_statistics = {
        search_path.pk: (
            search_path.page_observation_count,
            search_path.page_success_count,
            search_path.page_success_probability,
            search_path.page_alpha,
        )
        for search_path in page_obj.object_list
    }
    show_edit_search_path_id = None
    show_add_job_posting_observation_id = None
    show_edit_job_posting_observation_id = None
    submitted_job_posting_form = None
    submitted_job_posting_observation_id = None
    show_edit_source_type = None
    submitted_source_form = None

    if request.method == "POST":
        start_search_observation_id = request.POST.get(
            "start_search_observation",
            "",
        ).strip()
        complete_search_observation_id = request.POST.get(
            "complete_search_observation",
            "",
        ).strip()
        delete_search_observation_id = request.POST.get(
            "delete_search_observation",
            "",
        ).strip()
        add_job_posting_observation_id = request.POST.get(
            "add_job_posting",
            "",
        ).strip()
        save_job_posting_observation_id = request.POST.get(
            "save_job_posting",
            "",
        ).strip()
        delete_job_posting_observation_id = request.POST.get(
            "delete_job_posting",
            "",
        ).strip()
        update_job_posting_apply_to_id = request.POST.get(
            "update_job_posting_apply_to",
            "",
        ).strip()
        evaluate_job_posting_id = request.POST.get(
            "evaluate_job_posting",
            "",
        ).strip()
        save_source_company_id = request.POST.get(
            "save_source_company",
            "",
        ).strip()
        save_source_platform_id = request.POST.get(
            "save_source_platform",
            "",
        ).strip()
        redirect_params = {"page": page_obj.number}
        if search_text:
            redirect_params["search"] = search_text
        redirect_url = f"{reverse('job_search')}?{urlencode(redirect_params)}"
        current_search_path = (
            SearchPath.objects.select_related("company", "platform")
            .filter(pk=current_search_path_id)
            .first()
            if current_search_path_id is not None
            else None
        )

        if (
            save_source_company_id
            and current_search_path is not None
            and str(current_search_path.company_id) == save_source_company_id
        ):
            submitted_source_form = CompanyForm(
                request.POST,
                instance=current_search_path.company,
                prefix=f"job-search-company-{current_search_path.company_id}",
            )
            if submitted_source_form.is_valid():
                submitted_source_form.save()
                return redirect(redirect_url)
            show_edit_source_type = "company"
        elif (
            save_source_platform_id
            and current_search_path is not None
            and str(current_search_path.platform_id) == save_source_platform_id
        ):
            submitted_source_form = PlatformForm(
                request.POST,
                instance=current_search_path.platform,
                prefix=f"job-search-platform-{current_search_path.platform_id}",
            )
            if submitted_source_form.is_valid():
                submitted_source_form.save()
                return redirect(redirect_url)
            show_edit_source_type = "platform"

        elif (
            current_search_path_id is not None
            and start_search_observation_id == str(current_search_path_id)
        ):
            SearchObservation.objects.create(search_path_id=current_search_path_id)
            return redirect(redirect_url)
        if complete_search_observation_id and current_search_path_id is not None:
            with transaction.atomic():
                observation = (
                    SearchObservation.objects.select_related("job_posting")
                    .filter(
                        pk=complete_search_observation_id,
                        search_path_id=current_search_path_id,
                        complete=False,
                    )
                    .first()
                )
                if observation is not None:
                    observation.complete = True
                    observation.save(update_fields=["complete"])
                    if (
                        observation.job_posting is not None
                        and observation.job_posting.apply_to is True
                    ):
                        Application.objects.get_or_create(
                            job_posting=observation.job_posting
                        )
            return redirect(redirect_url)
        if delete_search_observation_id and current_search_path_id is not None:
            SearchObservation.objects.filter(
                pk=delete_search_observation_id,
                search_path_id=current_search_path_id,
                complete=False,
            ).delete()
            return redirect(redirect_url)

        if add_job_posting_observation_id and current_search_path_id is not None:
            observation = SearchObservation.objects.filter(
                pk=add_job_posting_observation_id,
                search_path_id=current_search_path_id,
                complete=False,
                job_posting__isnull=True,
            ).first()
            if observation is not None:
                submitted_job_posting_observation_id = observation.pk
                submitted_job_posting_form = JobPostingForm(
                    request.POST,
                    prefix=f"add-job-posting-{observation.pk}",
                )
                if submitted_job_posting_form.is_valid():
                    observation.job_posting = submitted_job_posting_form.save()
                    observation.save(update_fields=["job_posting"])
                    return redirect(redirect_url)
                show_add_job_posting_observation_id = observation.pk

        elif save_job_posting_observation_id and current_search_path_id is not None:
            observation = SearchObservation.objects.select_related("job_posting").filter(
                pk=save_job_posting_observation_id,
                search_path_id=current_search_path_id,
                complete=False,
                job_posting__isnull=False,
            ).first()
            if observation is not None:
                submitted_job_posting_observation_id = observation.pk
                submitted_job_posting_form = JobPostingForm(
                    request.POST,
                    instance=observation.job_posting,
                    prefix=f"edit-job-posting-{observation.pk}",
                )
                if submitted_job_posting_form.is_valid():
                    submitted_job_posting_form.save()
                    return redirect(redirect_url)
                show_edit_job_posting_observation_id = observation.pk

        elif delete_job_posting_observation_id and current_search_path_id is not None:
            observation = SearchObservation.objects.select_related("job_posting").filter(
                pk=delete_job_posting_observation_id,
                search_path_id=current_search_path_id,
                complete=False,
                job_posting__isnull=False,
            ).first()
            if observation is not None:
                observation.job_posting.delete()
                return redirect(redirect_url)

        elif (
            update_job_posting_apply_to_id
            and not evaluate_job_posting_id
            and current_search_path_id is not None
        ):
            observation = SearchObservation.objects.select_related("job_posting").filter(
                pk=update_job_posting_apply_to_id,
                search_path_id=current_search_path_id,
                complete=False,
                job_posting__isnull=False,
            ).first()
            apply_to_value = request.POST.get("apply_to")
            if observation is not None and apply_to_value in {"true", "false", "unknown"}:
                observation.job_posting.apply_to = {
                    "true": True,
                    "false": False,
                    "unknown": None,
                }[apply_to_value]
                observation.job_posting.save(update_fields=["apply_to"])
            return redirect(redirect_url)

        elif evaluate_job_posting_id and current_search_path_id is not None:
            observation = SearchObservation.objects.select_related("job_posting").filter(
                pk=evaluate_job_posting_id,
                search_path_id=current_search_path_id,
                complete=False,
                job_posting__isnull=False,
            ).first()
            if observation is not None:
                try:
                    evaluation = evaluate_job_posting(observation.job_posting)
                except JobEvaluationError as error:
                    messages.error(request, f"AI evaluation failed: {error}")
                else:
                    observation.job_posting.ai_recommend_apply = evaluation.apply
                    observation.job_posting.apply_to = evaluation.apply
                    observation.job_posting.ai_explanation = evaluation.explanation
                    observation.job_posting.save(
                        update_fields=[
                            "ai_recommend_apply",
                            "apply_to",
                            "ai_explanation",
                        ]
                    )
                    messages.success(request, "AI evaluation completed.")
            return redirect(redirect_url)

        if (
            add_job_posting_observation_id
            or save_job_posting_observation_id
            or delete_job_posting_observation_id
            or update_job_posting_apply_to_id
            or evaluate_job_posting_id
            or save_source_company_id
            or save_source_platform_id
        ):
            formset = SearchPathFormSet(queryset=page_queryset)
        else:
            formset = SearchPathFormSet(request.POST, queryset=page_queryset)
            if "save_search_path" in request.POST and formset.is_valid():
                formset.save()
                return redirect(redirect_url)
            show_edit_search_path_id = request.POST.get("edit_search_path", "").strip()
    else:
        formset = SearchPathFormSet(queryset=page_queryset)

    for form in formset:
        (
            form.instance.page_observation_count,
            form.instance.page_success_count,
            form.instance.page_success_probability,
            form.instance.page_alpha,
        ) = page_statistics[form.instance.pk]

    current_search_path = formset.forms[0].instance if formset.forms else None
    source_edit_form = None
    if current_search_path is not None:
        if current_search_path.company_id is not None:
            source_edit_form = (
                submitted_source_form
                if show_edit_source_type == "company"
                else CompanyForm(
                    instance=current_search_path.company,
                    prefix=f"job-search-company-{current_search_path.company_id}",
                )
            )
        elif current_search_path.platform_id is not None:
            source_edit_form = (
                submitted_source_form
                if show_edit_source_type == "platform"
                else PlatformForm(
                    instance=current_search_path.platform,
                    prefix=f"job-search-platform-{current_search_path.platform_id}",
                )
            )
    pending_search_observations = []
    if current_search_path is not None and current_search_path.pending:
        pending_search_observations = list(
            SearchObservation.objects.filter(
                search_path=current_search_path,
                complete=False,
            )
            .select_related("job_posting")
            .order_by("-created")
        )
        for observation in pending_search_observations:
            if observation.pk == submitted_job_posting_observation_id:
                observation.job_posting_form = submitted_job_posting_form
            elif observation.job_posting_id is None:
                observation.job_posting_form = JobPostingForm(
                    prefix=f"add-job-posting-{observation.pk}",
                )
            else:
                observation.job_posting_form = JobPostingForm(
                    instance=observation.job_posting,
                    prefix=f"edit-job-posting-{observation.pk}",
                )

    return render(
        request,
        "app/job_search.html",
        {
            "formset": formset,
            "page_obj": page_obj,
            "search_text": search_text,
            "search_path_options": search_path_options,
            "pending_search_observations": pending_search_observations,
            "show_edit_search_path_id": show_edit_search_path_id,
            "show_add_job_posting_observation_id": show_add_job_posting_observation_id,
            "show_edit_job_posting_observation_id": show_edit_job_posting_observation_id,
            "current_search_path": current_search_path,
            "source_edit_form": source_edit_form,
            "show_edit_source_type": show_edit_source_type,
        },
    )


def _feature_wait_parts(wait_value: Any) -> Any:
    """Executes this callable."""
    if not wait_value:
        return 0, 0, 0

    total_days = wait_value.days
    months = total_days // 30
    remaining_days = total_days % 30
    weeks = remaining_days // 7
    days = remaining_days % 7
    return months, weeks, days


def _add_calendar_months(date_value: Any, months: Any) -> Any:
    """Executes this callable."""
    if not months:
        return date_value

    total_month_index = (date_value.month - 1) + months
    year = date_value.year + (total_month_index // 12)
    month = (total_month_index % 12) + 1
    day = min(date_value.day, monthrange(year, month)[1])
    return date_value.replace(year=year, month=month, day=day)


def _one_year_ago(date_value: Any) -> Any:
    """Executes this callable."""
    return _add_calendar_months(date_value, -12)


def _feature_due_date(feature: Any) -> Any:
    """Executes this callable."""
    if not feature.updated or not feature.wait:
        return None

    months, weeks, days = _feature_wait_parts(feature.wait)
    due_date = _add_calendar_months(feature.updated, months)
    return due_date + timedelta(weeks=weeks, days=days)


def _resolve_feature_link_url(request: Any, link_text: Any) -> Any:
    """Executes this callable."""
    if link_text.startswith("https://"):
        return link_text
    return urljoin(request.build_absolute_uri("/"), link_text)


def _ordered_feature_queryset() -> Any:
    """Executes this callable."""
    features = list(Feature.objects.all())
    ordered_ids = [
        feature.pk
        for feature in sorted(
            features,
            key=lambda feature: (
                _feature_due_date(feature) is None,
                _feature_due_date(feature) or date.max,
                feature.name,
                feature.pk,
            ),
        )
    ]

    if not ordered_ids:
        return Feature.objects.none()

    preserved_order = Case(
        *[When(pk=pk, then=Value(index)) for index, pk in enumerate(ordered_ids)],
        output_field=IntegerField(),
    )
    return Feature.objects.filter(pk__in=ordered_ids).order_by(preserved_order)


def features_view(request: Any) -> Any:
    """Executes this callable."""
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    selected_feature_id = request.POST.get("feature_id") or request.GET.get("feature_id", "")
    selected_feature_id = selected_feature_id.strip()

    all_features = _ordered_feature_queryset()
    selected_feature = all_features.filter(pk=selected_feature_id).first() if selected_feature_id else None
    is_filtered = selected_feature is not None
    queryset = all_features.filter(pk=selected_feature.pk) if selected_feature is not None else all_features
    page_obj = None

    if not is_filtered:
        paginator = Paginator(queryset, 1)
        page_obj = paginator.get_page(page_number)
        queryset = page_obj.object_list

    displayed_feature = selected_feature if selected_feature is not None else queryset.first()
    selected_feature_links = (
        FeatureLink.objects.filter(feature=displayed_feature).order_by("url", "pk")
        if displayed_feature is not None
        else FeatureLink.objects.none()
    )
    selected_feature_platform_features = (
        PlatformFeature.objects
        .select_related("platform", "feature")
        .filter(feature=displayed_feature)
        .order_by(
            F("updated").asc(nulls_first=True),
            "platform__name",
            "feature__name",
        )
        if displayed_feature is not None
        else PlatformFeature.objects.none()
    )
    feature_notes_form = (
        FeatureNotesForm(instance=displayed_feature, prefix="feature-notes")
        if displayed_feature is not None
        else None
    )

    if request.method == "POST":
        add_feature_requested = bool(request.POST.get("add_feature"))
        save_feature_notes_requested = "save_feature_notes" in request.POST
        if save_feature_notes_requested and displayed_feature is not None:
            feature_notes_form = FeatureNotesForm(
                request.POST,
                instance=displayed_feature,
                prefix="feature-notes",
            )
        new_form = (
            FeatureCreateForm(request.POST, prefix="new")
            if add_feature_requested
            else FeatureCreateForm(prefix="new")
        )
        new_link_form = FeatureLinkForm(request.POST, prefix="new-link")
        feature_formset_submitted = "form-TOTAL_FORMS" in request.POST
        feature_link_formset_submitted = "feature-links-TOTAL_FORMS" in request.POST
        platform_feature_formset_submitted = (
            "selected-feature-platform-features-TOTAL_FORMS" in request.POST
        )
        formset = (
            FeatureFormSet(request.POST, queryset=queryset)
            if feature_formset_submitted
            else FeatureFormSet(queryset=queryset)
        )
        feature_link_formset = (
            FeatureLinkFormSet(
                request.POST,
                queryset=selected_feature_links,
                prefix="feature-links",
            )
            if feature_link_formset_submitted
            else FeatureLinkFormSet(
                queryset=selected_feature_links,
                prefix="feature-links",
            )
        )
        selected_feature_platform_feature_formset = (
            PlatformFeatureFormSet(
                request.POST,
                queryset=selected_feature_platform_features,
                prefix="selected-feature-platform-features",
            )
            if platform_feature_formset_submitted
            else PlatformFeatureFormSet(
                queryset=selected_feature_platform_features,
                prefix="selected-feature-platform-features",
            )
        )

        add_feature_link_requested = bool(request.POST.get("add_feature_link"))
        save_selected_feature_platform_features_requested = (
            "save_selected_feature_platform_features" in request.POST
        )
        delete_feature_id = request.POST.get("delete_feature", "").strip()
        delete_feature_link_id = request.POST.get("delete_feature_link", "").strip()
        redirect_params = {}
        if not is_filtered and page_obj is not None:
            redirect_params["page"] = page_obj.number
        elif selected_feature is not None:
            redirect_params["feature_id"] = selected_feature.pk

        if add_feature_requested:
            if new_form.is_valid():
                with transaction.atomic():
                    feature = new_form.save()
                    PlatformFeature.objects.bulk_create(
                        [
                            PlatformFeature(platform=platform, feature=feature)
                            for platform in Platform.objects.all()
                        ]
                    )
                return redirect(f"{request.path}?feature_id={feature.pk}")
        elif add_feature_link_requested:
            if displayed_feature is not None and new_link_form.is_valid():
                feature_link = new_link_form.save(commit=False)
                feature_link.feature = displayed_feature
                feature_link.save()
                query_string = urlencode(redirect_params)
                return redirect(f"{request.path}?{query_string}" if query_string else request.path)
        elif save_feature_notes_requested:
            if feature_notes_form is not None and feature_notes_form.is_valid():
                feature_notes_form.save()
                query_string = urlencode(redirect_params)
                return redirect(
                    f"{request.path}?{query_string}" if query_string else request.path
                )
        elif save_selected_feature_platform_features_requested:
            if displayed_feature is not None and selected_feature_platform_feature_formset.is_valid():
                selected_feature_platform_feature_formset.save()
                query_string = urlencode(redirect_params)
                return redirect(f"{request.path}?{query_string}" if query_string else request.path)
        elif delete_feature_id:
            Feature.objects.filter(pk=delete_feature_id).delete()
            if str(selected_feature_id) == delete_feature_id:
                redirect_params.pop("feature_id", None)
            query_string = urlencode(redirect_params)
            return redirect(f"{request.path}?{query_string}" if query_string else request.path)
        elif delete_feature_link_id:
            if displayed_feature is not None:
                FeatureLink.objects.filter(
                    pk=delete_feature_link_id,
                    feature=displayed_feature,
                ).delete()
            query_string = urlencode(redirect_params)
            return redirect(f"{request.path}?{query_string}" if query_string else request.path)
        else:
            is_formset_valid = formset.is_valid() if feature_formset_submitted else True
            if is_formset_valid:
                if feature_formset_submitted:
                    formset.save()
                query_string = urlencode(redirect_params)
                return redirect(f"{request.path}?{query_string}" if query_string else request.path)
    else:
        new_form = FeatureCreateForm(prefix="new")
        formset = FeatureFormSet(queryset=queryset)
        new_link_form = FeatureLinkForm(prefix="new-link")
        feature_link_formset = FeatureLinkFormSet(
            queryset=selected_feature_links,
            prefix="feature-links",
        )
        selected_feature_platform_feature_formset = PlatformFeatureFormSet(
            queryset=selected_feature_platform_features,
            prefix="selected-feature-platform-features",
        )

    for form in formset.forms:
        form.instance.due_date = _feature_due_date(form.instance)

    for form in feature_link_formset.forms:
        form.instance.resolved_url = _resolve_feature_link_url(request, form.instance.url)

    current_date = timezone.now().astimezone(USER_TIMEZONE).date()

    return render(
        request,
        "app/features.html",
        {
            "all_features": all_features,
            "current_date": current_date,
            "feature_page_obj": page_obj,
            "displayed_feature": displayed_feature,
            "is_filtered": is_filtered,
            "new_form": new_form,
            "new_link_form": new_link_form,
            "one_year_ago_date": _one_year_ago(current_date),
            "selected_feature_platform_feature_formset": selected_feature_platform_feature_formset,
            "selected_feature": selected_feature,
            "selected_feature_id": selected_feature_id,
            "feature_link_formset": feature_link_formset,
            "feature_notes_form": feature_notes_form,
            "formset": formset,
        },
    )


def _normalize_search_query(query: Any) -> Any:
    """Executes this callable."""
    return re.sub(r"\s+", " ", query.strip()).casefold()


def _build_search_cache_key(query: Any) -> Any:
    """Executes this callable."""
    normalized_query = _normalize_search_query(query)
    query_hash = hashlib.sha256(normalized_query.encode("utf-8")).hexdigest()
    return f"freelancer-project-search:{query_hash}"


def _build_search_redirect_url(query: Any, page_number: Any=None) -> Any:
    """Executes this callable."""
    query_params = {"query": query}
    if page_number:
        query_params["page"] = page_number
    return f"{reverse('freelancer_search')}?{urlencode(query_params)}"


def _timestamp_to_datetime(timestamp: Any) -> Any:
    """Executes this callable."""
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, UTC)


def _get_cached_projects_for_query(query: Any) -> Any:
    """Executes this callable."""
    normalized_query = _normalize_search_query(query)
    # Cache keys use normalized input so equivalent user queries share results.
    cache_key = _build_search_cache_key(normalized_query)
    return normalized_query, cache.get(cache_key)


def _get_project_from_cached_results(query: Any, freelancer_project_id: Any) -> Any:
    """Executes this callable."""
    normalized_query, cached_projects = _get_cached_projects_for_query(query)
    logger.info(
        "Freelancer project save cache lookup",
        extra={
            "normalized_query": normalized_query,
            "freelancer_project_id": freelancer_project_id,
            "results_from_cache": cached_projects is not None,
        },
    )
    if cached_projects is None:
        return normalized_query, None

    selected_project = next(
        (
            project
            for project in cached_projects
            if str(project.get("id")) == str(freelancer_project_id)
        ),
        None,
    )
    return normalized_query, selected_project


def _save_freelancer_project(project_data: Any) -> Any:
    """Executes this callable."""
    freelancer_project_id = project_data["id"]
    budget = project_data.get("budget") or {}
    bid_stats = project_data.get("bid_stats") or {}
    upgrades = project_data.get("upgrades") or {}
    jobs = project_data.get("jobs") or []

    freelancer_project, _ = FreelancerProject.objects.update_or_create(
        freelancer_id=freelancer_project_id,
        defaults={
            "title": project_data.get("title", ""),
            "description": project_data.get("description") or "",
            "status": project_data.get("status", ""),
            "deleted": project_data.get("deleted", False),
            "project_type": project_data.get("type", ""),
            "submitted_at": _timestamp_to_datetime(project_data.get("submitdate")),
            "bid_period_days": project_data.get("bidperiod"),
            "free_bids_expire_at": _timestamp_to_datetime(
                project_data.get("freebids_expire")
            ),
            "budget_min": budget.get("minimum"),
            "budget_max": budget.get("maximum"),
            "bid_count": bid_stats.get("bid_count"),
            "bid_avg": bid_stats.get("bid_avg"),
            "urgent": upgrades.get("urgent", False),
            "featured": upgrades.get("featured", False),
            "nonpublic": upgrades.get("nonpublic", False),
            "enterprise": upgrades.get("enterprise", False),
            "premium": upgrades.get("premium", False),
            "sealed": upgrades.get("sealed", False),
            "nda_required": upgrades.get("NDA", False),
            "raw_json": project_data,
        },
    )

    freelancer_skills = []
    for job in jobs:
        job_id = job.get("id")
        if job_id is None:
            continue

        freelancer_skill, _ = FreelancerSkill.objects.update_or_create(
            id=job_id,
            defaults={
                "name": job.get("name", ""),
                "category_id": job.get("category", {}).get("id"),
                "category_name": job.get("category", {}).get("name"),
            },
        )
        freelancer_skills.append(freelancer_skill)

    freelancer_project.freelancer_skills.set(freelancer_skills)
    return freelancer_project


def _fetch_all_projects_from_api(query: Any) -> Any:
    """Executes this callable."""
    session = Session(oauth_token=settings.FREELANCER_TOKEN)
    project_details = create_get_projects_project_details_object(
        full_description=True,
        jobs=True,
    )
    logger.info("Freelancer search API request", extra={"normalized_query": query})
    response = search_projects(
        session,
        query=query,
        project_details=project_details,
        limit=SEARCH_API_RESULT_LIMIT,
        offset=0,
    )
    projects = response.get("projects", [])

    for project in projects:
        submitdate = project.get("submitdate")
        project["submitdate_datetime"] = (
            str(datetime.fromtimestamp(submitdate, UTC).date())
            if submitdate is not None
            else ""
        )

    logger.info(
        "Freelancer search API response",
        extra={
            "normalized_query": query,
            "project_count": len(projects),
        },
    )
    return projects


def _fetch_all_projects(query: Any, force_refresh: Any=False) -> Any:
    """Executes this callable."""
    normalized_query = _normalize_search_query(query)
    cache_key = _build_search_cache_key(normalized_query)
    logger.info(
        "Freelancer search cache lookup",
        extra={
            "normalized_query": normalized_query,
            "results_from_cache": not force_refresh,
            "force_refresh": force_refresh,
        },
    )

    if not force_refresh:
        cached_projects = cache.get(cache_key)
        if cached_projects is not None:
            logger.info(
                "Freelancer search cache hit",
                extra={
                    "normalized_query": normalized_query,
                    "results_from_cache": True,
                    "project_count": len(cached_projects),
                },
            )
            return cached_projects, True

    logger.info(
        "Freelancer search cache miss",
        extra={
            "normalized_query": normalized_query,
            "results_from_cache": False,
            "force_refresh": force_refresh,
        },
    )
    projects = _fetch_all_projects_from_api(normalized_query)
    cache.set(cache_key, projects, SEARCH_CACHE_TIMEOUT)
    logger.info(
        "Freelancer search cache store",
        extra={
            "normalized_query": normalized_query,
            "results_from_cache": False,
            "project_count": len(projects),
        },
    )
    return projects, False


def search_view(request: Any) -> Any:
    """Executes this callable."""
    if request.method == "POST":
        query = request.POST.get("query", "").strip()
        if not query:
            return redirect(request.path)

        return redirect(f"{request.path}?{urlencode({'query': query})}")

    query = request.GET.get("query", "").strip()
    page_number = request.GET.get("page") or 1
    force_refresh = request.GET.get("refresh") == "1"
    all_projects = []
    page_obj = None
    results_from_cache = False
    search_error_message = ""

    if query:
        try:
            all_projects, results_from_cache = _fetch_all_projects(
                query,
                force_refresh=force_refresh,
            )
        except ProjectsNotFoundException as exc:
            error_message = str(exc)
            if "You have made too many of these requests" in error_message:
                logger.warning(
                    "Freelancer search rate limited",
                    extra={"normalized_query": _normalize_search_query(query)},
                )
                search_error_message = FREELANCER_RATE_LIMIT_MESSAGE
            else:
                raise
        else:
            paginator = Paginator(all_projects, SEARCH_PAGE_SIZE)
            page_obj = paginator.get_page(page_number)
            project_ids = [
                project.get("id")
                for project in page_obj.object_list
                if project.get("id") is not None
            ]
            saved_project_ids = set(
                FreelancerProject.objects.filter(
                    freelancer_id__in=project_ids,
                ).values_list("freelancer_id", flat=True)
            )
            page_projects = [
                {
                    **project,
                    "is_saved": project.get("id") in saved_project_ids,
                }
                for project in page_obj.object_list
            ]
    else:
        page_projects = []

    return render(
        request,
        "app/search.html",
        {
            "query": query,
            "projects": page_projects if page_obj else [],
            "page_obj": page_obj,
            "total_projects": len(all_projects),
            "results_from_cache": results_from_cache,
            "search_error_message": search_error_message,
        }
    )


@require_POST
def save_freelancer_project_view(request: Any) -> Any:
    """Executes this callable."""
    freelancer_project_id = request.POST.get("project_id", "").strip()
    query = request.POST.get("query", "").strip()
    page_number = request.POST.get("page", "").strip()
    redirect_url = _build_search_redirect_url(query, page_number or None)

    if not freelancer_project_id or not query:
        messages.error(
            request,
            "The selected Freelancer project could not be saved. Please try the search again.",
        )
        return redirect(redirect_url)

    normalized_query, selected_project = _get_project_from_cached_results(
        query,
        freelancer_project_id,
    )
    if selected_project is None:
        logger.warning(
            "Freelancer project save failed: project not found in cache",
            extra={
                "normalized_query": normalized_query,
                "freelancer_project_id": freelancer_project_id,
            },
        )
        messages.error(
            request,
            "That Freelancer project is no longer available in the cached search results. Please search again.",
        )
        return redirect(redirect_url)

    saved_project = _save_freelancer_project(selected_project)
    logger.info(
        "Freelancer project saved",
        extra={
            "normalized_query": normalized_query,
            "freelancer_project_id": saved_project.freelancer_id,
        },
    )
    messages.success(
        request,
        f'Saved "{saved_project.title}".',
    )
    return redirect(redirect_url)


@xframe_options_sameorigin
def resume_view(request: Any) -> Any:
    """Executes this callable."""
    is_administrator = is_career_administrator(request.user)
    profile_settings = ProfileSetting.objects.filter(
        key__in=[
            "location",
            "email",
            "phone",
            "linkedin_url",
            "github_url",
            "resume_summary",
        ]
    )
    profile_by_key = {
        setting.key: setting.value
        for setting in profile_settings
        if setting.value
    }
    if not is_administrator:
        for contact_key in ("location", "email", "phone"):
            profile_by_key.pop(contact_key, None)

    roles = (
        Role.objects
        .filter(is_public=True)
        .select_related("company", "company__address", "company__address__city")
        .prefetch_related("tasks")
        .order_by("-start_date")
    )

    projects = (
        Project.objects
        .filter(resume_ready=True)
        .prefetch_related("tasks")
        .order_by("sort_order", "-start_date", "title")
    )

    education = Education.objects.all().order_by("-end_date")

    skills = Skill.objects.filter(resume_ready=True).order_by(
        "type",
        "-rating",
        "name",
    )

    return render(
        request,
        "app/resume.html",
        {
            "profile": profile_by_key,
            "show_contact_toggle": is_administrator,
            "roles": roles,
            "projects": projects,
            "education": education,
            "skills": skills,
        },
    )


@xframe_options_sameorigin
def references_view(request: Any) -> Any:
    """Executes this callable."""
    references = (
        Reference.objects
        .select_related(
            "role",
            "role__company",
            "education",
            "education__school",
        )
        .order_by("-preferred", "name")
    )

    return render(
        request,
        "app/references.html",
        {
            "references": references,
        },
    )


@xframe_options_sameorigin
def experience_view(request: Any) -> Any:
    """Executes this callable."""
    is_administrator = is_career_administrator(request.user)
    if is_administrator:
        requested_mode = request.GET.get("mode")
        if requested_mode in {"presentation", "application_tools", "editing"}:
            request.session["experience_display_mode"] = requested_mode
        experience_mode = request.session.get(
            "experience_display_mode",
            "presentation",
        )
    else:
        experience_mode = "presentation"

    roles = Role.objects
    if not is_administrator:
        roles = roles.filter(is_public=True)
    role_prefetches = [
        Prefetch(
            "tasks",
            queryset=RoleTask.objects.order_by("sort_order", "id"),
        ),
        Prefetch(
            "skills",
            queryset=Skill.objects.order_by("name"),
        ),
    ]
    if experience_mode == "application_tools":
        role_prefetches.append(
            Prefetch(
                "supervisors",
                queryset=Supervisor.objects.order_by("id"),
            )
        )
    roles = (
        roles
        .select_related(
            "company",
            "company__address",
            "company__address__city",
            "company__address__city__state",
        )
        .prefetch_related(*role_prefetches)
        .order_by("-start_date", "-id")
    )

    if experience_mode == "application_tools":
        for role in roles:
            role.copy_payload = _build_role_copy_payload(role)
    elif experience_mode == "editing":
        all_skills = list(Skill.objects.order_by("name", "pk"))
        for role in roles:
            role.core_edit_form = RoleCoreEditForm(
                instance=role,
                prefix=f"role-{role.pk}-core",
            )
            role.details_edit_form = RoleDetailsEditForm(
                instance=role,
                prefix=f"role-{role.pk}-details",
            )
            role.skills_edit_form = RoleSkillsEditForm(
                instance=role,
                prefix=f"role-{role.pk}-skills",
            )
            role.task_edit_formset = RoleTaskEditFormSet(
                instance=role,
                prefix=f"role-{role.pk}-tasks",
            )
            role_skill_ids = {skill.pk for skill in role.skills.all()}
            role.editing_skills = [
                skill for skill in all_skills if skill.pk in role_skill_ids
            ]
            role.editing_available_skills = [
                skill for skill in all_skills if skill.pk not in role_skill_ids
            ]

    return render(
        request,
        "app/experience.html",
        {
            "roles": roles,
            "experience_mode": experience_mode,
            "show_experience_mode_switch": is_administrator,
        },
    )


@xframe_options_sameorigin
def portfolio_skills_view(request: Any) -> Any:
    """Render public skills or the administrator's tools for managing them."""
    is_administrator = is_career_administrator(request.user)
    skill_grid = []
    if is_administrator:
        requested_mode = request.GET.get("mode")
        if requested_mode in {
            "presentation",
            "application_tools",
            "editing",
            "editing_grid",
        }:
            request.session["portfolio_skills_display_mode"] = requested_mode
        skills_mode = request.session.get(
            "portfolio_skills_display_mode",
            "presentation",
        )
    else:
        skills_mode = "presentation"

    if skills_mode == "editing":
        return skill_formset_view(request, portfolio_editing=True)

    if skills_mode == "presentation":
        role_queryset = Role.objects.select_related("company").order_by(
            "-start_date",
            "title",
            "pk",
        )
        project_queryset = Project.objects.order_by("sort_order", "title", "pk")
        if not is_administrator:
            role_queryset = role_queryset.filter(is_public=True)
            project_queryset = project_queryset.filter(is_public=True)
        skills = (
            Skill.objects.filter(rating__gt=0)
            .prefetch_related(
                Prefetch("role_set", queryset=role_queryset, to_attr="used_roles"),
                Prefetch("projects", queryset=project_queryset, to_attr="used_projects"),
                Prefetch(
                    "courses",
                    queryset=Course.objects.select_related("education__school").order_by(
                        "sort_order",
                        "title",
                        "pk",
                    ),
                    to_attr="used_courses",
                ),
            )
            .order_by("-rating", "name", "pk")
        )
        for skill in skills:
            skill.word_cloud_size = 1 + ((skill.rating - 1) * 0.45)
    elif skills_mode == "editing_grid":
        skills = list(Skill.objects.order_by("name", "pk"))
        configured_types = list(Skill.SKILL_TYPES)
        configured_type_values = {value for value, _ in configured_types}
        additional_types = sorted(
            {
                skill.type
                for skill in skills
                if skill.type and skill.type not in configured_type_values
            }
        )
        skill_types = [("", "Unspecified"), *configured_types]
        skill_types.extend((skill_type, skill_type) for skill_type in additional_types)
        skill_grid = []
        for resume_ready, resume_label in (
            (True, "Resume ready"),
            (False, "Not resume ready"),
        ):
            type_rows = []
            for skill_type, skill_type_label in skill_types:
                cells = []
                for rating in range(5, -1, -1):
                    cells.append(
                        {
                            "rating": rating,
                            "skills": [
                                skill
                                for skill in skills
                                if skill.rating == rating
                                and skill.type == skill_type
                                and skill.resume_ready is resume_ready
                            ],
                        }
                    )
                type_rows.append(
                    {
                        "type": skill_type,
                        "type_label": skill_type_label,
                        "cells": cells,
                    }
                )
            skill_grid.append(
                {
                    "resume_ready": resume_ready,
                    "label": resume_label,
                    "type_rows": type_rows,
                }
            )
    else:
        skills = Skill.objects.order_by("-rating", "name", "pk")
    if skills_mode == "application_tools":
        skills = skills.order_by("type", "-rating", "name", "pk")
        for skill in skills:
            skill.copy_payload = skill.name
    return render(
        request,
        "app/portfolio_skills.html",
        {
            "skills": skills,
            "skill_grid": skill_grid,
            "skills_mode": skills_mode,
            "show_skills_mode_switch": is_administrator,
        },
    )


@require_POST
def update_portfolio_skill_grid_view(request: Any) -> JsonResponse:
    """Update a skill's grid dimensions for the career administrator."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    try:
        payload = json.loads(request.body)
        skill_id = int(payload["skill_id"])
        rating = int(payload["rating"])
        skill_type = payload["type"]
        resume_ready = payload["resume_ready"]
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid grid update."}, status=400)

    if (
        isinstance(skill_type, bool)
        or not isinstance(skill_type, str)
        or isinstance(resume_ready, bool) is False
    ):
        return JsonResponse({"error": "Invalid grid update."}, status=400)

    skill = get_object_or_404(Skill, pk=skill_id)
    skill.rating = rating
    skill.type = skill_type
    skill.resume_ready = resume_ready
    try:
        skill.full_clean()
    except ValidationError as error:
        return JsonResponse({"errors": error.message_dict}, status=400)
    skill.save(update_fields=["rating", "type", "resume_ready"])
    return JsonResponse({"message": "Skill updated."})


@require_POST
def save_experience_role_section_view(request: Any, role_id: Any, section: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    role = get_object_or_404(Role, pk=role_id)
    form_classes = {
        "core": RoleCoreEditForm,
        "details": RoleDetailsEditForm,
        "skills": RoleSkillsEditForm,
    }
    form_class = form_classes.get(section)
    if form_class is None:
        return JsonResponse({"error": "Unknown role section."}, status=404)

    form = form_class(
        request.POST,
        instance=role,
        prefix=f"role-{role.pk}-{section}",
    )
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)

    form.save()
    return JsonResponse({"message": "Changes saved."})


@require_POST
def save_experience_role_tasks_view(request: Any, role_id: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    role = get_object_or_404(Role, pk=role_id)
    formset = RoleTaskEditFormSet(
        request.POST,
        instance=role,
        prefix=f"role-{role.pk}-tasks",
    )
    if not formset.is_valid():
        errors = {}
        for index, form in enumerate(formset.forms, start=1):
            for field, messages in form.errors.get_json_data().items():
                errors[f"Task {index}: {field}"] = messages
        if formset.non_form_errors():
            errors["tasks"] = [
                {"message": message}
                for message in formset.non_form_errors()
            ]
        return JsonResponse({"errors": errors}, status=400)

    with transaction.atomic():
        for sort_order, form in enumerate(formset.ordered_forms):
            task = form.save(commit=False)
            task.sort_order = sort_order
            if task.pk is None:
                task.save()
            else:
                task.save(update_fields=["description", "resume_ready", "sort_order"])

    return JsonResponse({"message": "Role tasks saved."})


@xframe_options_sameorigin
def residencies_view(request: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        raise PermissionDenied("This page is only available to the Career administrator.")

    residencies = (
        Residency.objects
        .select_related(
            "address",
            "address__city",
            "address__city__state",
        )
        .order_by("-start_date", "-id")
    )

    for residency in residencies:
        residency.copy_payload = _build_residency_copy_payload(residency)

    return render(
        request,
        "app/residencies.html",
        {"residencies": residencies},
    )


@xframe_options_sameorigin
def projects_view(request: Any) -> Any:
    """Executes this callable."""
    is_administrator = is_career_administrator(request.user)
    if is_administrator:
        requested_mode = request.GET.get("mode")
        if requested_mode in {"presentation", "application_tools", "editing"}:
            request.session["projects_display_mode"] = requested_mode
        projects_mode = request.session.get(
            "projects_display_mode",
            "application_tools",
        )
    else:
        projects_mode = "presentation"

    projects = (
        Project.objects.filter(is_public=True)
        .prefetch_related(
            Prefetch(
                "tasks",
                queryset=ProjectTask.objects.order_by("sort_order", "id"),
            ),
            Prefetch(
                "skills",
                queryset=Skill.objects.order_by("name"),
            ),
        )
        .order_by("sort_order", "-start_date", "title")
    )

    if projects_mode == "application_tools":
        for project in projects:
            project.copy_payload = _build_project_copy_payload(project)
    elif projects_mode == "editing":
        all_skills = list(Skill.objects.order_by("name", "pk"))
        for project in projects:
            project.core_edit_form = ProjectCoreEditForm(
                instance=project,
                prefix=f"project-{project.pk}-core",
            )
            project.details_edit_form = ProjectDetailsEditForm(
                instance=project,
                prefix=f"project-{project.pk}-details",
            )
            project.skills_edit_form = ProjectSkillsEditForm(
                instance=project,
                prefix=f"project-{project.pk}-skills",
            )
            project.task_edit_formset = ProjectTaskEditFormSet(
                instance=project,
                prefix=f"project-{project.pk}-tasks",
            )
            project_skill_ids = {skill.pk for skill in project.skills.all()}
            project.editing_skills = [
                skill for skill in all_skills if skill.pk in project_skill_ids
            ]
            project.editing_available_skills = [
                skill for skill in all_skills if skill.pk not in project_skill_ids
            ]

    return render(
        request,
        "app/projects.html",
        {
            "projects": projects,
            "projects_mode": projects_mode,
            "show_projects_mode_switch": is_administrator,
        },
    )


@xframe_options_sameorigin
def project_er_diagram_view(request: Any, project_id: int) -> Any:
    """Renders a project's Mermaid E/R diagram when it is available."""
    projects = Project.objects.filter(mermaid_er_diagram__gt="")
    if not is_career_administrator(request.user):
        projects = projects.filter(is_public=True)

    project = get_object_or_404(projects, pk=project_id)
    return render(request, "app/project_er_diagram.html", {"project": project})


@xframe_options_sameorigin
def project_site_map_view(request: Any, project_id: int) -> Any:
    """Render a project's Mermaid sitemap when it is available."""
    projects = Project.objects.filter(mermaid_site_map__gt="")
    if not is_career_administrator(request.user):
        projects = projects.filter(is_public=True)

    project = get_object_or_404(projects, pk=project_id)
    if project.github_url.rstrip("/") == CAREER_PROJECT_GITHUB_URL:
        # The Career project already has a detailed, maintained sitemap template.
        return render(request, "app/site_flowchart.html")

    return render(
        request,
        "app/project_er_diagram.html",
        {
            "project": project,
            "diagram_name": "Site Map",
            "mermaid_source": project.mermaid_site_map,
        },
    )


def _project_management_redirect(include_inactive: Any, selected_project_id: Any="") -> Any:
    """Executes this callable."""
    query_params = {}
    if include_inactive:
        query_params["inactive"] = "1"
    if selected_project_id:
        query_params["project_id"] = selected_project_id
    suffix = f"?{urlencode(query_params)}" if query_params else ""
    return redirect(f"{reverse('project_management')}{suffix}")


def _project_management_access_denied(request: Any) -> None:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        raise PermissionDenied("This page is only available to the Career administrator.")


def _format_toggl_duration(duration_seconds: Any) -> Any:
    """Executes this callable."""
    hours, remaining_seconds = divmod(duration_seconds, 3600)
    minutes, seconds = divmod(remaining_seconds, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    if not parts:
        parts.append(f"{seconds} second{'s' if seconds != 1 else ''}")
    return " ".join(parts)


def project_management_view(request: Any) -> Any:
    """Executes this callable."""
    _project_management_access_denied(request)
    seed_default_checklist_items()
    include_inactive = request.GET.get("inactive") == "1" or request.POST.get("inactive") == "1"
    selected_project_id = (
        request.POST.get("selected_project_id")
        or request.GET.get("project_id", "")
    ).strip()
    invalid_checklist_forms = {}
    checklist_item_formset = None
    new_checklist_item_form = None
    checklist_item_queryset = ChecklistItem.objects.order_by("id")

    if request.method == "POST":
        action = request.POST.get("action", "")
        project_id = request.POST.get("project_id", "")
        project = get_object_or_404(Project, pk=project_id) if project_id else None
        if action == "add_checklist_item":
            new_checklist_item_form = ChecklistItemForm(
                request.POST,
                prefix="new-checklist-item",
            )
            if new_checklist_item_form.is_valid():
                with transaction.atomic():
                    checklist_item = new_checklist_item_form.save()
                    ProjectChecklist.objects.bulk_create(
                        [
                            ProjectChecklist(
                                project_id=project_id,
                                checklist_item=checklist_item,
                            )
                            for project_id in Project.objects.values_list("pk", flat=True)
                        ]
                    )
                messages.success(request, "Checklist item added to every project.")
                return _project_management_redirect(include_inactive)
            messages.error(request, "Checklist item was not added. Please correct the errors.")
        elif action == "save_checklist_items":
            checklist_item_formset = ChecklistItemFormSet(
                request.POST,
                queryset=checklist_item_queryset,
                prefix="checklist-items",
            )
            if checklist_item_formset.is_valid():
                try:
                    with transaction.atomic():
                        checklist_item_formset.save()
                except ProtectedError:
                    messages.error(
                        request,
                        "A checklist item already used by a project cannot be deleted.",
                    )
                else:
                    messages.success(request, "Checklist items saved.")
                    return _project_management_redirect(include_inactive)
            else:
                messages.error(request, "Checklist items were not saved. Please correct the errors.")
        elif action == "save_project" and project is not None:
            form = ProjectManagementForm(request.POST, instance=project, prefix=f"project-{project.pk}")
            if form.is_valid():
                form.save()
                messages.success(request, f"Saved management settings for {project.title}.")
            else:
                messages.error(request, "Project settings were not saved. Please correct the errors.")
        elif action == "save_checklist" and project is not None:
            item = get_object_or_404(ChecklistItem, pk=request.POST.get("checklist_item_id"))
            response = ProjectChecklist.objects.filter(
                project=project,
                checklist_item=item,
            ).first() or ProjectChecklist(
                project=project,
                checklist_item=item,
            )
            form = ProjectChecklistForm(request.POST, instance=response, prefix=f"checklist-{item.pk}")
            if form.is_valid():
                response = form.save(commit=False)
                response.project = project
                response.checklist_item = item
                response.save()
                messages.success(request, f"Saved {item.name}.")
            else:
                invalid_checklist_forms[(project.pk, item.pk)] = form
                messages.error(request, f"{item.name} was not saved. Please correct the errors.")
        elif action == "set_checklist_archived" and project is not None:
            item = get_object_or_404(ChecklistItem, pk=request.POST.get("checklist_item_id"))
            response, _ = ProjectChecklist.objects.get_or_create(
                project=project,
                checklist_item=item,
            )
            response.archived = request.POST.get("archived") == "1"
            response.save(update_fields=["archived"])
            messages.success(request, f"Updated archive state for {item.name}.")
        elif action == "add_action_item" and project is not None:
            form = ProjectActionItemForm(request.POST, prefix=f"new-action-{project.pk}")
            if form.is_valid():
                item = form.save(commit=False)
                item.project = project
                item.sort_order = project.action_items.count()
                item.save()
                messages.success(request, "Action item added.")
            else:
                messages.error(request, "Action item was not added.")
        elif action == "save_action_item":
            item = get_object_or_404(ProjectActionItem, pk=request.POST.get("action_item_id"))
            form = ProjectActionItemForm(request.POST, instance=item, prefix=f"action-{item.pk}")
            if form.is_valid():
                form.save()
                messages.success(request, "Action item saved.")
            else:
                messages.error(request, "Action item was not saved.")
        elif action in {"complete_action_item", "reopen_action_item", "delete_action_item"}:
            item = get_object_or_404(ProjectActionItem, pk=request.POST.get("action_item_id"))
            if action == "delete_action_item":
                item.delete()
                messages.success(request, "Action item deleted.")
            else:
                item.completed_at = timezone.now() if action == "complete_action_item" else None
                item.save(update_fields=["completed_at"])
                messages.success(request, "Action item updated.")
        else:
            messages.error(request, "Unknown Project Management action.")
        if (
            not invalid_checklist_forms
            and checklist_item_formset is None
            and new_checklist_item_form is None
        ):
            return _project_management_redirect(include_inactive, selected_project_id)

    if checklist_item_formset is None:
        checklist_item_formset = ChecklistItemFormSet(
            queryset=checklist_item_queryset,
            prefix="checklist-items",
        )
    if new_checklist_item_form is None:
        new_checklist_item_form = ChecklistItemForm(prefix="new-checklist-item")

    all_projects = list(Project.objects.order_by("sort_order", "title", "pk"))
    tracked_totals = {
        row["project_id"]: row["total_seconds"]
        for row in (
            TogglTimeEntry.objects.filter(
                project_id__in=[project.pk for project in all_projects],
                is_deleted_at_source=False,
                is_running=False,
                is_ambiguous=False,
            )
            .values("project_id")
            .annotate(total_seconds=Sum("duration_seconds"))
        )
    }
    for project in all_projects:
        project._alpha_total_seconds = tracked_totals.get(project.pk, 0)
        alpha = project.alpha
        project.management_selection_label = (
            f"{project.title} ({alpha:.2f})" if alpha is not None else f"{project.title} (N/A)"
        )

    search_projects = sorted(
        (
            project
            for project in all_projects
            if project.is_active or include_inactive
        ),
        key=lambda project: (
            project.alpha is None,
            project.alpha if project.alpha is not None else 0,
            project.title.casefold(),
            project.pk,
        ),
    )
    selected_project = next(
        (project for project in search_projects if str(project.pk) == selected_project_id),
        None,
    )
    if selected_project is not None:
        selected_project = (
            Project.objects.filter(pk=selected_project.pk)
            .prefetch_related(
                Prefetch(
                    "checklist_responses",
                    queryset=ProjectChecklist.objects.select_related("checklist_item"),
                ),
                Prefetch(
                    "action_items",
                    queryset=ProjectActionItem.objects.order_by(
                        "completed_at", "sort_order", "pk"
                    ),
                ),
            )
            .get()
        )
        selected_project._alpha_total_seconds = tracked_totals.get(selected_project.pk, 0)
        alpha = selected_project.alpha
        selected_project.management_selection_label = (
            f"{selected_project.title} ({alpha:.2f})"
            if alpha is not None
            else f"{selected_project.title} (N/A)"
        )
    projects = [selected_project] if selected_project is not None else []
    checklist_items = list(ChecklistItem.objects.order_by("id"))
    for project in projects:
        response_by_item = {response.checklist_item_id: response for response in project.checklist_responses.all()}
        project.management_form = ProjectManagementForm(instance=project, prefix=f"project-{project.pk}")
        project.management_checklist = []
        for item in checklist_items:
            form = invalid_checklist_forms.get((project.pk, item.pk))
            response = form.instance if form else response_by_item.get(item.pk) or ProjectChecklist(
                project=project,
                checklist_item=item,
            )
            project.management_checklist.append(
                {
                    "item": item,
                    "response": response,
                    "form": form or ProjectChecklistForm(instance=response, prefix=f"checklist-{item.pk}"),
                    "review_due": review_is_due(response),
                }
            )
        project.management_checklist.sort(
            key=lambda checklist: (
                checklist["response"].update_due is not None,
                checklist["response"].update_due or date.min,
                checklist["item"].pk,
            )
        )
        project.open_action_items = [item for item in project.action_items.all() if item.completed_at is None]
        project.completed_action_items = [item for item in project.action_items.all() if item.completed_at is not None]
        project.new_action_item_form = ProjectActionItemForm(prefix=f"new-action-{project.pk}")
        for item in project.action_items.all():
            item.management_form = ProjectActionItemForm(instance=item, prefix=f"action-{item.pk}")

    now = timezone.localtime()
    week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    four_weeks_start = week_start - timedelta(weeks=3)
    dashboard_weeks = []
    dashboard_projects = []
    dashboard_legend = []
    if selected_project is None:
        dashboard_projects = search_projects
        week_starts = [week_start - timedelta(weeks=offset) for offset in range(3, -1, -1)]
        weekly_annotations = {
            f"week_{index}_seconds": Sum(
                Case(
                    When(
                        started_at__gte=start,
                        started_at__lt=start + timedelta(days=7),
                        then=F("duration_seconds"),
                    ),
                    default=Value(0),
                    output_field=IntegerField(),
                )
            )
            for index, start in enumerate(week_starts)
        }
        weekly_totals_by_project = {
            row["project_id"]: [
                row.get(f"week_{index}_seconds") or 0
                for index in range(len(week_starts))
            ]
            for row in (
                TogglTimeEntry.objects.filter(
                    project_id__in=[project.pk for project in dashboard_projects],
                    is_deleted_at_source=False,
                    is_running=False,
                    is_ambiguous=False,
                )
                .values("project_id")
                .annotate(**weekly_annotations)
            )
        }
        chart_max_seconds = max(
            (
                total_seconds
                for project_totals in weekly_totals_by_project.values()
                for total_seconds in project_totals
            ),
            default=0,
        )
        chart_colors = (
            "#2563eb",
            "#dc2626",
            "#16a34a",
            "#9333ea",
            "#ea580c",
            "#0891b2",
            "#be123c",
            "#4d7c0f",
        )
        dashboard_legend = sorted(
            (
                {
                    "project": project,
                    "color": chart_colors[index % len(chart_colors)],
                    "alpha": project.alpha,
                }
                for index, project in enumerate(dashboard_projects)
            ),
            key=lambda entry: (
                entry["alpha"] is None,
                entry["alpha"] if entry["alpha"] is not None else 0,
                entry["project"].title.casefold(),
                entry["project"].pk,
            ),
        )
        for index, start in enumerate(week_starts):
            dashboard_weeks.append(
                {
                    "start": start,
                    "end": start + timedelta(days=6),
                    "projects": [
                        {
                            "project": project,
                            "hours": weekly_totals_by_project.get(
                                project.pk,
                                [0] * len(week_starts),
                            )[index]
                            / 3600,
                            "height": (
                                weekly_totals_by_project.get(
                                    project.pk,
                                    [0] * len(week_starts),
                                )[index]
                                / chart_max_seconds
                                * 100
                                if chart_max_seconds
                                else 0
                            ),
                            "color": chart_colors[project_index % len(chart_colors)],
                        }
                        for project_index, project in enumerate(dashboard_projects)
                    ],
                }
            )
    if selected_project is not None:
        selected_entries = TogglTimeEntry.objects.filter(
            project=selected_project,
            is_deleted_at_source=False,
            is_running=False,
            is_ambiguous=False,
        )
        totals = {"week": 0, "four_weeks": 0, "total": 0}
        toggl_project_totals = {}
        for entry in selected_entries:
            totals["total"] += entry.duration_seconds
            if entry.source_project_id or entry.source_project_name:
                source_project_name = (
                    entry.source_project_name
                    or f"Toggl project #{entry.source_project_id}"
                )
                toggl_project_totals[source_project_name] = (
                    toggl_project_totals.get(source_project_name, 0)
                    + entry.duration_seconds
                )
            if entry.started_at >= week_start:
                totals["week"] += entry.duration_seconds
            if entry.started_at >= four_weeks_start:
                totals["four_weeks"] += entry.duration_seconds
        selected_project.time_totals = {
            key: value / 3600 for key, value in totals.items()
        }
        selected_project.toggl_project_totals = sorted(
            [
                {
                    "name": name,
                    "duration": _format_toggl_duration(seconds),
                    "seconds": seconds,
                }
                for name, seconds in toggl_project_totals.items()
            ],
            key=lambda entry: entry["name"].casefold(),
        )
    sync_status = TogglSyncStatus.objects.filter(pk=1).first()
    return render(
        request,
        "app/project_management.html",
        {
            "projects": projects,
            "all_projects": all_projects,
            "search_projects": search_projects,
            "selected_project": selected_project,
            "selected_project_id": selected_project_id,
            "include_inactive": include_inactive,
            "dashboard_projects": dashboard_projects,
            "dashboard_legend": dashboard_legend,
            "dashboard_weeks": dashboard_weeks,
            "checklist_item_formset": checklist_item_formset,
            "new_checklist_item_form": new_checklist_item_form,
            "sync_status": sync_status,
            "toggl_import_days": default_import_days(),
            "toggl_is_configured": toggl_is_configured(),
        },
    )


@require_POST
def sync_toggl_view(request: Any) -> Any:
    """Executes this callable."""
    _project_management_access_denied(request)
    days_back_value = request.POST.get("days_back", "").strip()
    try:
        if not days_back_value.isdecimal():
            raise TogglSyncError("Days back must be a positive whole number.")
        days_back = int(days_back_value)
        if days_back <= 0:
            raise TogglSyncError("Days back must be a positive whole number.")
        result = sync_toggl_time_entries(days_back=days_back)
    except TogglSyncError as error:
        messages.error(request, f"Toggl sync failed: {error}")
    else:
        messages.success(
            request,
            "Toggl synced: "
            f"{result.created} created, {result.updated} updated, "
            f"{result.ambiguous} ambiguous, {result.running} running skipped from totals.",
        )
    return _project_management_redirect(
        request.POST.get("inactive") == "1",
        request.POST.get("selected_project_id", "").strip(),
    )


@require_POST
def save_project_section_view(request: Any, project_id: Any, section: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    project = get_object_or_404(Project, pk=project_id)
    form_classes = {
        "core": ProjectCoreEditForm,
        "details": ProjectDetailsEditForm,
        "skills": ProjectSkillsEditForm,
    }
    form_class = form_classes.get(section)
    if form_class is None:
        return JsonResponse({"error": "Unknown project section."}, status=404)

    form = form_class(
        request.POST,
        instance=project,
        prefix=f"project-{project.pk}-{section}",
    )
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)

    form.save()
    return JsonResponse({"message": "Changes saved."})


@require_POST
def save_project_tasks_view(request: Any, project_id: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    project = get_object_or_404(Project, pk=project_id)
    formset = ProjectTaskEditFormSet(
        request.POST,
        instance=project,
        prefix=f"project-{project.pk}-tasks",
    )
    if not formset.is_valid():
        errors = {}
        for index, form in enumerate(formset.forms, start=1):
            for field, messages in form.errors.get_json_data().items():
                errors[f"Task {index}: {field}"] = messages
        if formset.non_form_errors():
            errors["tasks"] = [
                {"message": message}
                for message in formset.non_form_errors()
            ]
        return JsonResponse({"errors": errors}, status=400)

    with transaction.atomic():
        for sort_order, form in enumerate(formset.ordered_forms):
            task = form.save(commit=False)
            task.sort_order = sort_order
            if task._state.adding:
                task.save()
            else:
                task.save(update_fields=["description", "resume_ready", "sort_order"])

    return JsonResponse({"message": "Project tasks saved."})


@require_POST
def save_project_order_view(request: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    try:
        project_ids = [int(project_id) for project_id in request.POST.getlist("project_ids")]
    except (TypeError, ValueError):
        return JsonResponse({"error": "Invalid project order."}, status=400)

    if len(project_ids) != len(set(project_ids)):
        return JsonResponse({"error": "Invalid project order."}, status=400)

    projects = list(Project.objects.filter(pk__in=project_ids))
    if len(projects) != len(project_ids) or len(project_ids) != Project.objects.count():
        return JsonResponse({"error": "Invalid project order."}, status=400)

    projects_by_id = {project.pk: project for project in projects}
    with transaction.atomic():
        for sort_order, project_id in enumerate(project_ids):
            project = projects_by_id[project_id]
            project.sort_order = sort_order
            project.save(update_fields=["sort_order"])

    return JsonResponse({"message": "Project order saved."})


@xframe_options_sameorigin
def courses_view(request: Any) -> Any:
    """Executes this callable."""
    is_administrator = is_career_administrator(request.user)
    if is_administrator:
        requested_mode = request.GET.get("mode")
        if requested_mode in {"presentation", "application_tools", "editing"}:
            request.session["education_display_mode"] = requested_mode
        education_mode = request.session.get(
            "education_display_mode",
            "application_tools",
        )
    else:
        education_mode = "presentation"

    courses = (
        Course.objects
        .select_related(
            "education",
            "education__school",
            "education__school__city",
            "education__school__city__state",
        )
        .prefetch_related(
            Prefetch(
                "skills",
                queryset=Skill.objects.order_by("name"),
            ),
        )
        .order_by("sort_order", "title")
    )

    if education_mode == "application_tools":
        for course in courses:
            course.copy_payload = _build_course_copy_payload(course)

    grouped_courses_by_program = {}
    program_order = []

    for course in courses:
        program_name = ", ".join(
            part
            for part in [course.education.degree, course.education.field_of_study]
            if part
        ) or "Other"
        if program_name not in grouped_courses_by_program:
            grouped_courses_by_program[program_name] = []
            program_order.append(program_name)
        grouped_courses_by_program[program_name].append(course)

    grouped_courses = [
        {
            "program": program_name,
            "courses": grouped_courses_by_program[program_name],
            "education": grouped_courses_by_program[program_name][0].education,
            "degree": grouped_courses_by_program[program_name][0].education.degree,
            "field_of_study": grouped_courses_by_program[program_name][0].education.field_of_study,
            "start_date_payload": _build_date_copy_payload(
                grouped_courses_by_program[program_name][0].education.start_date
            ),
            "end_date_payload": _build_date_copy_payload(
                grouped_courses_by_program[program_name][0].education.end_date
            ),
            "gpa": (
                str(grouped_courses_by_program[program_name][0].education.gpa)
                if grouped_courses_by_program[program_name][0].education.gpa is not None
                else ""
            ),
            "honors": grouped_courses_by_program[program_name][0].education.honors.strip(),
            "description": grouped_courses_by_program[program_name][0].education.description.strip(),
            "sort_date": max(
                (
                    course.education.end_date
                    or course.education.start_date
                    or course.id
                )
                for course in grouped_courses_by_program[program_name]
            ),
        }
        for program_name in program_order
    ]
    for group in grouped_courses:
        group["date_range"] = _format_date_range(
            group["education"].start_date,
            group["education"].end_date,
            not group["education"].end_date,
        )
        group["start_date"] = group["start_date_payload"]["display"]
        group["start_month"] = group["start_date_payload"]["month"]
        group["start_day"] = group["start_date_payload"]["day"]
        group["start_year"] = group["start_date_payload"]["year"]
        group["end_date"] = (
            "Present" if not group["education"].end_date else group["end_date_payload"]["display"]
        )
        group["end_month"] = "" if not group["education"].end_date else group["end_date_payload"]["month"]
        group["end_day"] = "" if not group["education"].end_date else group["end_date_payload"]["day"]
        group["end_year"] = "" if not group["education"].end_date else group["end_date_payload"]["year"]
    grouped_courses.sort(key=lambda group: group["sort_date"], reverse=True)

    if education_mode == "editing":
        all_skills = list(Skill.objects.order_by("name", "pk"))
        for group in grouped_courses:
            education = group["education"]
            group["education_edit_form"] = EducationEditForm(
                instance=education,
                prefix=f"education-{education.pk}",
            )
            for course in group["courses"]:
                course.edit_form = CourseEditForm(
                    instance=course,
                    prefix=f"course-{course.pk}-details",
                )
                course.skills_edit_form = CourseSkillsEditForm(
                    instance=course,
                    prefix=f"course-{course.pk}-skills",
                )
                course_skill_ids = {skill.pk for skill in course.skills.all()}
                course.editing_skills = [
                    skill for skill in all_skills if skill.pk in course_skill_ids
                ]
                course.editing_available_skills = [
                    skill for skill in all_skills if skill.pk not in course_skill_ids
                ]

    return render(
        request,
        "app/courses.html",
        {
            "courses": courses,
            "course_groups": grouped_courses,
            "education_mode": education_mode,
            "show_education_mode_switch": is_administrator,
        },
    )


@require_POST
def save_education_view(request: Any, education_id: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    education = get_object_or_404(Education, pk=education_id)
    form = EducationEditForm(
        request.POST,
        instance=education,
        prefix=f"education-{education.pk}",
    )
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)

    form.save()
    return JsonResponse({"message": "Education saved."})


@require_POST
def save_course_section_view(request: Any, course_id: Any, section: Any) -> Any:
    """Executes this callable."""
    if not is_career_administrator(request.user):
        return JsonResponse({"error": "Unauthorized."}, status=403)

    course = get_object_or_404(Course, pk=course_id)
    form_classes = {
        "details": CourseEditForm,
        "skills": CourseSkillsEditForm,
    }
    form_class = form_classes.get(section)
    if form_class is None:
        return JsonResponse({"error": "Unknown course section."}, status=404)

    form = form_class(
        request.POST,
        instance=course,
        prefix=f"course-{course.pk}-{section}",
    )
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)

    form.save()
    return JsonResponse({"message": "Course saved."})


@ensure_csrf_cookie
def connections_view(request: Any) -> Any:
    """Executes this callable."""
    return render(request, "app/connections.html")


@require_http_methods(["GET", "POST"])
def directions_view(request: Any) -> Any:
    """Executes this callable."""
    if request.method == "POST":
        direction = get_object_or_404(
            Direction,
            pk=request.POST.get("direction_id", ""),
        )
        if "delete_direction" in request.POST:
            direction.delete()
            messages.success(request, "Direction deleted.")
            return redirect("directions")

        description = request.POST.get("description", "").strip()
        if not description:
            messages.error(request, "A direction description is required.")
        else:
            direction.description = description
            direction.resolved = "resolved" in request.POST
            direction.save(update_fields=["description", "resolved"])
            messages.success(request, "Direction saved.")
        return redirect("directions")

    directions = Direction.objects.select_related(
        "connect__professional",
        "connect__recruiter",
    ).order_by(F("connect__meeting_at").asc(nulls_last=True), "pk")
    unresolved_directions = [
        direction for direction in directions if not direction.resolved
    ]
    resolved_directions = [
        direction for direction in directions if direction.resolved
    ]
    return render(
        request,
        "app/directions.html",
        {
            "unresolved_directions": unresolved_directions,
            "resolved_directions": resolved_directions,
            "direction_groups": (
                ("Unresolved", unresolved_directions),
                ("Resolved", resolved_directions),
            ),
        },
    )


def connection_events_view(request: Any) -> Any:
    """Executes this callable."""
    date_mode = request.GET.get("date_mode", "meeting")
    if date_mode in {"invite", "invite-professionals", "invite-recruiters"}:
        invite_filters = {"invite_date__isnull": False}
        if date_mode == "invite-professionals":
            invite_filters["professional__isnull"] = False
        elif date_mode == "invite-recruiters":
            invite_filters["recruiter__isnull"] = False
        connections = (
            Connect.objects.filter(**invite_filters)
            .select_related("professional", "recruiter")
            .order_by("invite_date", "pk")
        )
    elif date_mode == "to-review":
        connections = (
            Connect.objects.filter(meeting_at__isnull=False)
            .filter(Q(rating__isnull=True) | Q(notes__isnull=True) | Q(notes=""))
            .select_related("professional", "recruiter")
            .order_by("meeting_at", "pk")
        )
    else:
        date_mode = "meeting"
        connections = (
            Connect.objects.filter(meeting_at__isnull=False)
            .select_related("professional", "recruiter")
            .order_by("meeting_at", "pk")
        )

    is_invite_mode = date_mode in {
        "invite",
        "invite-professionals",
        "invite-recruiters",
    }
    events = [
        {
            "id": str(connection.pk),
            "title": connection.description,
            "start": (
                connection.invite_date.isoformat()
                if is_invite_mode
                else _calendar_datetime_value(connection.meeting_at)
            ),
            "end": (
                _calendar_datetime_value(connection.meeting_end)
                if not is_invite_mode and connection.meeting_end is not None
                else None
            ),
            "allDay": is_invite_mode,
            "extendedProps": {
                "status": connection.status,
                "description": connection.description,
                "rating": connection.rating,
                "notes": connection.notes,
            },
        }
        for connection in connections
    ]
    return JsonResponse(events, safe=False)


def connection_weekly_total_view(request: Any) -> Any:
    """Executes this callable."""
    date_mode = request.GET.get("date_mode", "meeting")
    today = timezone.localdate()
    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)

    if date_mode in {"invite", "invite-professionals", "invite-recruiters"}:
        invite_filters = {"invite_date__range": (week_start, week_end)}
        if date_mode == "invite-professionals":
            invite_filters["professional__isnull"] = False
        elif date_mode == "invite-recruiters":
            invite_filters["recruiter__isnull"] = False
        total = Connect.objects.filter(**invite_filters).count()
    elif date_mode == "to-review":
        total = (
            Connect.objects.filter(meeting_at__date__range=(week_start, week_end))
            .filter(Q(rating__isnull=True) | Q(notes__isnull=True) | Q(notes=""))
            .count()
        )
    else:
        total = Connect.objects.filter(
            meeting_at__date__range=(week_start, week_end),
        ).count()

    return JsonResponse({"total": total})


@require_POST
def update_connection_meeting_view(request: Any) -> Any:
    """Executes this callable."""
    try:
        payload = json.loads(request.body)
    except (TypeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid request data."}, status=400)

    connection_id = payload.get("id")
    start_value = payload.get("start")
    date_mode = payload.get("date_mode", "meeting")
    if date_mode not in {
        "meeting",
        "to-review",
        "invite",
        "invite-professionals",
        "invite-recruiters",
    }:
        return JsonResponse({"error": "Invalid date mode."}, status=400)

    is_meeting_mode = date_mode in {"meeting", "to-review"}
    meeting_at = None
    meeting_end = None
    invite_date = None
    if is_meeting_mode:
        meeting_at = parse_datetime(start_value) if isinstance(start_value, str) else None
        if meeting_at is None and payload.get("clear_meeting") is not True:
            return JsonResponse({"error": "A meeting datetime is required."}, status=400)
    else:
        invite_date = parse_date(start_value) if isinstance(start_value, str) else None
        if invite_date is None:
            return JsonResponse({"error": "An invite date is required."}, status=400)
    if not connection_id:
        return JsonResponse({"error": "A connection ID is required."}, status=400)

    try:
        connection = Connect.objects.get(pk=connection_id)
    except Connect.DoesNotExist:
        return JsonResponse({"error": "Connection not found."}, status=404)

    if meeting_at is not None and timezone.is_naive(meeting_at):
        meeting_at = timezone.make_aware(meeting_at, USER_TIMEZONE)

    if "meeting_end" in payload:
        meeting_end_value = payload["meeting_end"]
        if meeting_end_value in (None, ""):
            meeting_end = None
        elif isinstance(meeting_end_value, str):
            meeting_end = parse_datetime(meeting_end_value)
            if meeting_end is None:
                return JsonResponse({"error": "A valid meeting end is required."}, status=400)
            if timezone.is_naive(meeting_end):
                meeting_end = timezone.make_aware(meeting_end, USER_TIMEZONE)
        else:
            return JsonResponse({"error": "A valid meeting end is required."}, status=400)

        if meeting_at is not None and meeting_end is not None and meeting_end <= meeting_at:
            return JsonResponse(
                {"error": "Meeting end must be after the meeting start."},
                status=400,
            )

    rating = connection.rating
    if "rating" in payload:
        rating_value = payload["rating"]
        if rating_value in (None, ""):
            rating = None
        elif (
            isinstance(rating_value, int)
            and not isinstance(rating_value, bool)
            and 0 <= rating_value <= 5
        ):
            rating = rating_value
        else:
            return JsonResponse({"error": "Rating must be a whole number from 0 to 5."}, status=400)

    notes = connection.notes
    if "notes" in payload:
        notes_value = payload["notes"]
        if not isinstance(notes_value, str):
            return JsonResponse({"error": "Notes must be text."}, status=400)
        notes = notes_value

    description = connection.description
    if "description" in payload:
        description_value = payload["description"]
        if not isinstance(description_value, str):
            return JsonResponse({"error": "Description must be text."}, status=400)
        if len(description_value) > 200:
            return JsonResponse({"error": "Description must be 200 characters or fewer."}, status=400)
        description = description_value

    if is_meeting_mode:
        connection.meeting_at = meeting_at
        if meeting_at is None:
            connection.meeting_end = None
        elif "meeting_end" in payload:
            connection.meeting_end = meeting_end
    else:
        connection.invite_date = invite_date
    connection.description = description
    connection.rating = rating
    connection.notes = notes
    update_fields = ["description", "rating", "notes"]
    update_fields.append("meeting_at" if is_meeting_mode else "invite_date")
    if is_meeting_mode and ("meeting_end" in payload or meeting_at is None):
        update_fields.append("meeting_end")
    try:
        connection.save(update_fields=update_fields)
    except ValidationError as error:
        errors = error.message_dict.get("meeting_at", error.messages)
        return JsonResponse({"error": " ".join(errors)}, status=400)

    sync_failed = not _sync_connection_after_save(connection)
    sync_message = (
        "Connection saved, but Google Calendar sync failed."
        if sync_failed
        else "Connection saved and synchronized to Google Calendar."
    )

    return JsonResponse(
        {
            "id": str(connection.pk),
            "start": (
                connection.invite_date.isoformat()
                if not is_meeting_mode
                else _calendar_datetime_value(connection.meeting_at)
                if connection.meeting_at
                else None
            ),
            "date_mode": date_mode,
            "status": connection.status,
            "description": connection.description,
            "rating": connection.rating,
            "notes": connection.notes,
            "meeting_end": (
                _calendar_datetime_value(connection.meeting_end)
                if connection.meeting_end is not None
                else None
            ),
            "sync_message": sync_message,
            "sync_failed": sync_failed,
            "removed_from_calendar": is_meeting_mode and connection.meeting_at is None,
        }
    )


@require_POST
def delete_connection_view(request: Any) -> Any:
    """Executes this callable."""
    try:
        payload = json.loads(request.body)
    except (TypeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid request data."}, status=400)

    connection_id = payload.get("id")
    if not connection_id:
        return JsonResponse({"error": "A connection ID is required."}, status=400)

    try:
        connection = Connect.objects.get(pk=connection_id)
    except Connect.DoesNotExist:
        return JsonResponse({"error": "Connection not found."}, status=404)

    _delete_connection_with_google_event(connection)
    return JsonResponse({"id": str(connection_id)})


@require_http_methods(["GET", "POST"])
def connection_directions_view(request: Any, connection_id: Any) -> Any:
    """Executes this callable."""
    try:
        connection = Connect.objects.get(pk=connection_id)
    except Connect.DoesNotExist:
        return JsonResponse({"error": "Connection not found."}, status=404)

    if request.method == "POST":
        try:
            payload = json.loads(request.body)
        except (TypeError, json.JSONDecodeError):
            return JsonResponse({"error": "Invalid request data."}, status=400)

        description = payload.get("description")
        if not isinstance(description, str) or not description.strip():
            return JsonResponse({"error": "A direction description is required."}, status=400)

        Direction.objects.create(connect=connection, description=description.strip())

    directions = [
        {
            "id": direction.pk,
            "description": direction.description,
            "resolved": direction.resolved,
        }
        for direction in connection.directions.order_by("pk")
    ]
    return JsonResponse({"directions": directions})


@require_POST
def update_direction_view(request: Any, direction_id: Any) -> Any:
    """Executes this callable."""
    try:
        payload = json.loads(request.body)
    except (TypeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid request data."}, status=400)

    resolved = payload.get("resolved")
    if not isinstance(resolved, bool):
        return JsonResponse({"error": "Resolved must be true or false."}, status=400)

    try:
        direction = Direction.objects.get(pk=direction_id)
    except Direction.DoesNotExist:
        return JsonResponse({"error": "Direction not found."}, status=404)

    direction.resolved = resolved
    direction.save(update_fields=["resolved"])
    return JsonResponse(
        {
            "id": direction.pk,
            "description": direction.description,
            "resolved": direction.resolved,
        }
    )


@require_POST
def delete_direction_view(request: Any, direction_id: Any) -> Any:
    """Executes this callable."""
    try:
        direction = Direction.objects.get(pk=direction_id)
    except Direction.DoesNotExist:
        return JsonResponse({"error": "Direction not found."}, status=404)

    direction.delete()
    return JsonResponse({"id": direction_id})


def recruiter_formset_view(request: Any) -> Any:
    """Executes this callable."""
    page_number = request.POST.get("page") or request.GET.get("page") or 1
    selected_recruiter_id = (
        request.POST.get("recruiter_id") or request.GET.get("recruiter_id", "")
    ).strip()
    queryset = Recruiter.objects.prefetch_related("connects")
    current_date = timezone.localdate()
    current_datetime = timezone.now()
    all_recruiters = list(queryset)
    searchable_recruiters = sorted(
        all_recruiters,
        key=lambda recruiter: (recruiter.name.casefold(), recruiter.pk),
    )

    for recruiter in all_recruiters:
        recruiter.wait_display = _wait_months_display(recruiter.wait)
    all_recruiters.sort(
        key=lambda recruiter: (
            not recruiter.invite,
            recruiter.connect_due is None,
            recruiter.connect_due or current_date,
            recruiter.invite_due is None,
            recruiter.invite_due or current_date,
            recruiter.last_connected is None,
            recruiter.last_connected or current_datetime,
            recruiter.last_invited is None,
            recruiter.last_invited or current_date,
            recruiter.name.casefold(),
            recruiter.pk,
        )
    )
    selected_recruiter = next(
        (
            recruiter
            for recruiter in all_recruiters
            if str(recruiter.pk) == selected_recruiter_id
        ),
        None,
    )
    is_filtered = selected_recruiter is not None
    if is_filtered:
        recruiters = [selected_recruiter]
        page_obj = None
    else:
        paginator = Paginator(all_recruiters, 1)
        page_obj = paginator.get_page(page_number)
        recruiters = page_obj.object_list

    displayed_recruiter = recruiters[0] if recruiters else None
    companies = (
        displayed_recruiter.companies.order_by("name", "pk")
        if displayed_recruiter is not None
        else Company.objects.none()
    )
    available_companies = (
        Company.objects.exclude(recruiters=displayed_recruiter).order_by("name", "pk")
        if displayed_recruiter is not None
        else Company.objects.none()
    )
    referrals = (
        displayed_recruiter.referrals.order_by("name", "pk")
        if displayed_recruiter is not None
        else Recruiter.objects.none()
    )
    available_referrals = (
        Recruiter.objects.exclude(pk=displayed_recruiter.pk)
        .exclude(pk__in=referrals.values("pk"))
        .order_by("name", "pk")
        if displayed_recruiter is not None
        else Recruiter.objects.none()
    )
    referred_by = (
        displayed_recruiter.referred_by.order_by("name", "pk")
        if displayed_recruiter is not None
        else Recruiter.objects.none()
    )
    available_referrers = (
        Recruiter.objects.exclude(pk=displayed_recruiter.pk)
        .exclude(pk__in=referred_by.values("pk"))
        .order_by("name", "pk")
        if displayed_recruiter is not None
        else Recruiter.objects.none()
    )
    invitations = (
        Connect.objects.filter(
            recruiter=displayed_recruiter,
            invite_date__isnull=False,
        ).order_by("-invite_date", "-pk")
        if displayed_recruiter is not None
        else Connect.objects.none()
    )
    connection_notes = []
    if displayed_recruiter is not None:
        for connection in Connect.objects.filter(
            recruiter=displayed_recruiter,
        ).only("meeting_at", "invite_date", "notes"):
            notes = connection.notes.strip()
            if not notes:
                continue

            if connection.meeting_at is not None:
                connection_date = connection.meeting_at
                date_heading = timezone.localtime(connection_date).strftime("%Y-%m-%d %H:%M")
            elif connection.invite_date is not None:
                connection_date = datetime.combine(
                    connection.invite_date,
                    datetime.min.time(),
                    tzinfo=UTC,
                )
                date_heading = connection.invite_date.strftime("%Y-%m-%d")
            else:
                connection_date = datetime.min.replace(tzinfo=UTC)
                date_heading = "No connection date"

            connection_notes.append(
                {
                    "connection_date": connection_date,
                    "date_heading": date_heading,
                    "notes": notes,
                }
            )
        connection_notes.sort(key=lambda note: note["connection_date"], reverse=True)
    directions_by_meeting = (
        Direction.objects.filter(connect__recruiter=displayed_recruiter)
        .select_related("connect")
        .order_by(F("connect__meeting_at").desc(nulls_last=True), "pk")
        if displayed_recruiter is not None
        else Direction.objects.none()
    )
    unresolved_directions = [
        direction for direction in directions_by_meeting if not direction.resolved
    ]
    resolved_directions = [
        direction for direction in directions_by_meeting if direction.resolved
    ]
    current_page = page_obj.number if page_obj is not None else 1
    redirect_params = f"?page={current_page}"
    if selected_recruiter_id:
        redirect_params += f"&recruiter_id={selected_recruiter_id}"
    show_add_modal = False
    show_add_company_modal = False
    show_add_referral_modal = False
    show_add_referrer_modal = False
    show_edit_modal_id = None
    show_edit_invitation_id = None
    show_add_connection_modal = False
    invited_recruiter_id = request.GET.get("invited_recruiter", "").strip()
    invited_recruiter_name = (
        Recruiter.objects.filter(pk=invited_recruiter_id)
        .values_list("name", flat=True)
        .first()
        if invited_recruiter_id
        else None
    )
    invited_recruiter_first_name = (
        invited_recruiter_name.split(maxsplit=1)[0] if invited_recruiter_name else None
    )
    submitted_edit_form = None
    submitted_edit_recruiter_id = None
    submitted_invitation_form = None
    submitted_invitation_id = None
    connection_conflict_message = None

    if request.method == "POST":
        new_form = RecruiterForm(request.POST, prefix="new")
        new_company_form = CompanyForm(request.POST, prefix="new-company")
        new_referral_form = RecruiterForm(request.POST, prefix="new-referral")
        new_referrer_form = RecruiterForm(request.POST, prefix="new-referrer")
        new_connection_form = RecruiterConnectForm(
            request.POST,
            prefix="new-connection",
            require_invite_date=True,
        )
        add_recruiter_requested = "add_recruiter" in request.POST
        invite_recruiter_id = request.POST.get("invite_recruiter", "").strip()
        pass_recruiter_id = request.POST.get("pass_recruiter", "").strip()
        save_recruiter_id = request.POST.get("save_recruiter", "").strip()
        delete_recruiter_id = request.POST.get("delete_recruiter", "").strip()
        add_company_recruiter_id = request.POST.get("add_company", "").strip()
        add_new_company_recruiter_id = request.POST.get("add_new_company", "").strip()
        add_referral_recruiter_id = request.POST.get("add_referral", "").strip()
        add_new_referral_recruiter_id = request.POST.get(
            "add_new_referral", ""
        ).strip()
        referral_id = request.POST.get("referral_id", "").strip()
        add_referrer_recruiter_id = request.POST.get("add_referrer", "").strip()
        add_new_referrer_recruiter_id = request.POST.get(
            "add_new_referrer", ""
        ).strip()
        referrer_id = request.POST.get("referrer_id", "").strip()
        company_id = request.POST.get("company_id", "").strip()
        save_invitation_id = request.POST.get("save_invitation", "").strip()
        delete_invitation_id = request.POST.get("delete_invitation", "").strip()
        update_direction_id = request.POST.get("update_direction", "").strip()
        add_connection_recruiter_id = request.POST.get("add_connection", "").strip()

        if add_recruiter_requested:
            if new_form.is_valid():
                recruiter = new_form.save()
                return redirect(
                    f"{request.path}?page={current_page}&recruiter_id={recruiter.pk}"
                )
            show_add_modal = True
        elif add_company_recruiter_id:
            recruiter = Recruiter.objects.filter(pk=add_company_recruiter_id).first()
            company = Company.objects.filter(pk=company_id).first()
            if recruiter is not None and company is not None:
                recruiter.companies.add(company)
            return redirect(f"{request.path}{redirect_params}")
        elif add_new_company_recruiter_id:
            recruiter = Recruiter.objects.filter(
                pk=add_new_company_recruiter_id
            ).first()
            if recruiter is not None and new_company_form.is_valid():
                company = new_company_form.save()
                create_company_search_paths(company)
                recruiter.companies.add(company)
                return redirect(f"{request.path}{redirect_params}")
            show_add_company_modal = True
        elif add_referral_recruiter_id:
            recruiter = Recruiter.objects.filter(pk=add_referral_recruiter_id).first()
            referral = Recruiter.objects.filter(pk=referral_id).first()
            if recruiter is not None and referral is not None and recruiter != referral:
                recruiter.referrals.add(referral)
            return redirect(f"{request.path}{redirect_params}")
        elif add_new_referral_recruiter_id:
            recruiter = Recruiter.objects.filter(
                pk=add_new_referral_recruiter_id
            ).first()
            if recruiter is not None and new_referral_form.is_valid():
                referral = new_referral_form.save()
                recruiter.referrals.add(referral)
                return redirect(f"{request.path}{redirect_params}")
            show_add_referral_modal = True
        elif add_referrer_recruiter_id:
            recruiter = Recruiter.objects.filter(pk=add_referrer_recruiter_id).first()
            referrer = Recruiter.objects.filter(pk=referrer_id).first()
            if recruiter is not None and referrer is not None and recruiter != referrer:
                referrer.referrals.add(recruiter)
            return redirect(f"{request.path}{redirect_params}")
        elif add_new_referrer_recruiter_id:
            recruiter = Recruiter.objects.filter(
                pk=add_new_referrer_recruiter_id
            ).first()
            if recruiter is not None and new_referrer_form.is_valid():
                referrer = new_referrer_form.save()
                referrer.referrals.add(recruiter)
                return redirect(f"{request.path}{redirect_params}")
            show_add_referrer_modal = True
        elif update_direction_id:
            Direction.objects.filter(
                pk=update_direction_id,
                connect__recruiter=displayed_recruiter,
            ).update(resolved="direction_resolved" in request.POST)
            return redirect(f"{request.path}{redirect_params}")
        elif pass_recruiter_id:
            recruiter = Recruiter.objects.filter(pk=pass_recruiter_id).first()
            if recruiter is not None:
                with transaction.atomic():
                    Connect.objects.create(
                        recruiter=recruiter,
                        professional=None,
                        invite_date=timezone.localdate(),
                        description=f"Passed on {recruiter.name}",
                    )
                    recruiter.delete()
            return redirect(f"{request.path}{redirect_params}")
        elif add_connection_recruiter_id:
            recruiter = Recruiter.objects.filter(
                pk=add_connection_recruiter_id
            ).first()
            if recruiter is not None and new_connection_form.is_valid():
                connection = new_connection_form.save(commit=False)
                connection.recruiter = recruiter
                connection.professional = None
                connection.description = f"Ian x {recruiter.name}"
                try:
                    connection.save()
                except ValidationError as error:
                    conflict_message = _meeting_conflict_message(
                        error.message_dict.get("meeting_at", error.messages)
                    )
                    if conflict_message:
                        messages.error(request, conflict_message)
                        connection_conflict_message = conflict_message
                        new_connection_form = RecruiterConnectForm(
                            prefix="new-connection",
                            require_invite_date=True,
                        )
                        show_add_connection_modal = True
                    else:
                        raise
                else:
                    _sync_connection_after_save(connection)
                    return redirect(f"{request.path}{redirect_params}")
            conflict_message = _meeting_conflict_message(
                new_connection_form.errors.get("meeting_at", [])
            )
            if conflict_message:
                messages.error(request, conflict_message)
                connection_conflict_message = conflict_message
                new_connection_form = RecruiterConnectForm(
                    prefix="new-connection",
                    require_invite_date=True,
                )
            show_add_connection_modal = True
        elif delete_invitation_id:
            invitation = Connect.objects.filter(
                pk=delete_invitation_id,
                recruiter=displayed_recruiter,
                invite_date__isnull=False,
            ).first()
            if invitation is not None:
                _delete_connection_with_google_event(invitation)
            return redirect(f"{request.path}{redirect_params}")
        elif save_invitation_id:
            invitation = Connect.objects.filter(
                pk=save_invitation_id,
                recruiter=displayed_recruiter,
                invite_date__isnull=False,
            ).first()
            if invitation is not None:
                submitted_invitation_id = invitation.pk
                submitted_invitation_form = RecruiterConnectForm(
                    request.POST,
                    instance=invitation,
                    prefix=f"invitation-{invitation.pk}",
                )
                if submitted_invitation_form.is_valid():
                    try:
                        saved_connection = submitted_invitation_form.save()
                    except ValidationError as error:
                        conflict_message = _meeting_conflict_message(
                            error.message_dict.get("meeting_at", error.messages)
                        )
                        if conflict_message:
                            messages.error(request, conflict_message)
                            connection_conflict_message = conflict_message
                            invitation.refresh_from_db()
                            submitted_invitation_form = RecruiterConnectForm(
                                instance=invitation,
                                prefix=f"invitation-{invitation.pk}",
                            )
                            show_edit_invitation_id = invitation.pk
                        else:
                            raise
                    else:
                        if _sync_connection_after_save(saved_connection):
                            messages.success(
                                request,
                                "Connection saved and synchronized to Google Calendar.",
                            )
                        else:
                            messages.warning(
                                request,
                                "Connection saved, but Google Calendar sync failed.",
                            )
                        return redirect(f"{request.path}{redirect_params}")
                else:
                    conflict_message = _meeting_conflict_message(
                        submitted_invitation_form.errors.get("meeting_at", [])
                    )
                    if conflict_message:
                        messages.error(request, conflict_message)
                        connection_conflict_message = conflict_message
                        invitation.refresh_from_db()
                        submitted_invitation_form = RecruiterConnectForm(
                            instance=invitation,
                            prefix=f"invitation-{invitation.pk}",
                        )
                show_edit_invitation_id = invitation.pk
        elif invite_recruiter_id:
            recruiter = Recruiter.objects.filter(pk=invite_recruiter_id).first()
            if recruiter is not None:
                Connect.objects.create(
                    recruiter=recruiter,
                    professional=None,
                    invite_date=timezone.localdate(),
                    description=f"Ian x {recruiter.name}",
                )
                return redirect(
                    f"{request.path}{redirect_params}"
                    f"&invited_recruiter={recruiter.pk}"
                )
            return redirect(f"{request.path}{redirect_params}")
        elif delete_recruiter_id:
            Recruiter.objects.filter(pk=delete_recruiter_id).delete()
            return redirect(f"{request.path}{redirect_params}")
        elif save_recruiter_id:
            recruiter = Recruiter.objects.filter(pk=save_recruiter_id).first()
            if recruiter is not None:
                submitted_edit_recruiter_id = recruiter.pk
                submitted_edit_form = RecruiterForm(
                    request.POST,
                    instance=recruiter,
                    prefix=f"edit-{recruiter.pk}",
                )
                if submitted_edit_form.is_valid():
                    submitted_edit_form.save()
                    return redirect(f"{request.path}{redirect_params}")
                show_edit_modal_id = recruiter.pk
    else:
        new_form = RecruiterForm(prefix="new")
        new_company_form = CompanyForm(prefix="new-company")
        new_referral_form = RecruiterForm(prefix="new-referral")
        new_referrer_form = RecruiterForm(prefix="new-referrer")
        new_connection_form = RecruiterConnectForm(
            prefix="new-connection",
            require_invite_date=True,
        )

    for recruiter in recruiters:
        recruiter.edit_form = (
            submitted_edit_form
            if recruiter.pk == submitted_edit_recruiter_id
            else RecruiterForm(instance=recruiter, prefix=f"edit-{recruiter.pk}")
        )
    for invitation in invitations:
        invitation.edit_form = (
            submitted_invitation_form
            if invitation.pk == submitted_invitation_id
            else RecruiterConnectForm(
                instance=invitation,
                prefix=f"invitation-{invitation.pk}",
            )
        )

    return render(
        request,
        "app/recruiter_formset.html",
        {
            "new_form": new_form,
            "new_company_form": new_company_form,
            "new_referral_form": new_referral_form,
            "new_referrer_form": new_referrer_form,
            "new_connection_form": new_connection_form,
            "page_obj": page_obj,
            "recruiters": recruiters,
            "displayed_recruiter": displayed_recruiter,
            "companies": companies,
            "available_companies": available_companies,
            "referrals": referrals,
            "available_referrals": available_referrals,
            "referred_by": referred_by,
            "available_referrers": available_referrers,
            "invitations": invitations,
            "connection_notes": connection_notes,
            "unresolved_directions": unresolved_directions,
            "resolved_directions": resolved_directions,
            "all_recruiters": searchable_recruiters,
            "selected_recruiter": selected_recruiter,
            "selected_recruiter_id": selected_recruiter_id,
            "is_filtered": is_filtered,
            "current_page": current_page,
            "show_add_modal": show_add_modal,
            "show_add_company_modal": show_add_company_modal,
            "show_add_referral_modal": show_add_referral_modal,
            "show_add_referrer_modal": show_add_referrer_modal,
            "show_edit_modal_id": show_edit_modal_id,
            "show_edit_invitation_id": show_edit_invitation_id,
            "show_add_connection_modal": show_add_connection_modal,
            "connection_conflict_message": connection_conflict_message,
            "invited_recruiter_name": invited_recruiter_name,
            "invited_recruiter_first_name": invited_recruiter_first_name,
        },
    )

