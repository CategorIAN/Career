from typing import Any
from unittest.mock import MagicMock, call, patch
import json
from io import StringIO
from types import SimpleNamespace

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.contrib.messages import get_messages
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.cache import cache
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from freelancersdk.resources.projects.exceptions import ProjectsNotFoundException

from .models import (
    Application,
    ApplicationEmail,
    InterviewPracticeMessage,
    InterviewPracticeSession,
    Address,
    City,
    Company,
    Country,
    Course,
    ChecklistItem,
    Direction,
    Education,
    Feature,
    FeatureLink,
    FreelancerProject,
    FreelancerSkill,
    JobPosting,
    Platform,
    ProfileSetting,
    PlatformSkill,
    Professional,
    ProfessionalConnect,
    Recruiter,
    Connect,
    Project,
    ProjectActionItem,
    ProjectChecklist,
    ProjectTask,
    Residency,
    Role,
    RoleTask,
    SearchObservation,
    SearchPath,
    SearchTerm,
    School,
    Skill,
    State,
    Supervisor,
    TogglSyncStatus,
    TogglTimeEntry,
    PlatformFeature,
)
from .views import (
    FREELANCER_RATE_LIMIT_MESSAGE,
    SEARCH_API_RESULT_LIMIT,
    _build_search_cache_key,
    _normalize_search_query,
)
from .services.google_calendar import sync_meeting_event, sync_professional_connect
from .services.google_calendar import get_calendar_service
from .services.gmail import (
    GmailError,
    apply_labels,
    apply_labels_and_archive,
    get_email,
    get_or_create_label,
    remove_labels,
    search_emails,
)
from .services.application_emails import refresh_application_email_html
from .services.google_auth import SCOPES, _missing_scopes, get_google_credentials
from .services.candidate_background import build_candidate_background
from .services.cover_letter import (
    CoverLetterParseError,
    CoverLetterRefusalError,
    generate_cover_letter,
)
from .services.cover_letter_pdf import build_cover_letter_pdf, cover_letter_filename
from .services.job_evaluation import (
    JobEvaluation,
    JobEvaluationParseError,
    JobEvaluationRefusalError,
    evaluate_job_posting,
)
from .services.search_paths import (
    create_company_search_paths,
    create_platform_search_paths,
    create_search_term_search_paths,
)
from .services.project_management import review_is_due
from .services.toggl import (
    TogglSyncError,
    import_time_entries,
    sync_toggl_time_entries,
    validate_import_days,
)
from .services.interview_practice import (
    InterviewPracticeAPIError,
    build_interview_context,
    generate_interviewer_response,
    start_interview,
)


def make_project(
    project_id: Any,
    *,
    title: Any=None,
    submitdate: Any=1721260800,
    jobs: Any=None,
    upgrades: Any=None,
    freebids_expire: Any=1721347200,
) -> dict[str, Any]:
    """Executes this callable."""
    return {
        "id": project_id,
        "title": title or f"Project {project_id}",
        "description": f"Description {project_id}",
        "status": "active",
        "deleted": False,
        "type": "fixed",
        "budget": {"minimum": 10, "maximum": 20},
        "currency": {"sign": "$", "code": "USD"},
        "bid_stats": {"bid_count": 3, "bid_avg": 15},
        "jobs": jobs if jobs is not None else [{"id": 11, "name": "Python"}],
        "submitdate": submitdate,
        "bidperiod": 7,
        "freebids_expire": freebids_expire,
        "upgrades": upgrades
        if upgrades is not None
        else {
            "urgent": False,
            "featured": False,
            "nonpublic": False,
            "enterprise": False,
            "premium": False,
            "sealed": False,
            "NDA": False,
        },
    }


class NavigationTemplateTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(self.administrator)

    def test_navigation_groups_every_destination_once_and_marks_active_folder(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(reverse("job_postings"))

        self.assertContains(response, "Portfolio")
        self.assertContains(response, "Management")
        self.assertContains(response, "Networking")
        self.assertContains(response, "Finding Work")
        self.assertContains(response, 'aria-label="Primary navigation"', html=False)
        self.assertContains(response, 'aria-controls="finding-work-submenu"', html=False)
        self.assertContains(response, 'aria-current="page" href="/job-postings/"', html=False)
        self.assertContains(response, "const navigationFolders", html=False)
        self.assertContains(response, 'event.key !== "Escape"', html=False)
        self.assertNotContains(response, 'addEventListener("pointerenter"', html=False)

        expected_destinations = (
            "resume",
            "references",
            "experience",
            "residencies",
            "projects",
            "portfolio_skills",
            "courses",
            "features",
            "platforms",
            "companies",
            "project_management",
            "professionals",
            "recruiters",
            "connections",
            "search_terms",
            "job_search",
            "job_postings",
            "job_applications",
            "companies_applied",
            "emails",
            "freelancer_search",
            "contact",
        )
        content = response.content.decode()
        for destination in expected_destinations:
            self.assertEqual(content.count(f'href="{reverse(destination)}"'), 1)
        self.assertLess(
            content.index('id="management-submenu"'),
            content.index(f'href="{reverse("search_terms")}"'),
        )
        self.assertLess(
            content.index(f'href="{reverse("search_terms")}"'),
            content.index('id="networking-submenu"'),
        )


class CareerAccessTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="another-user",
            password="test-password",
        )

    def test_administrator_can_access_management_navigation_and_pages(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        response = self.client.get(reverse("job_postings"))

        self.assertEqual(response.status_code, 200)
        for folder_name in ("Portfolio", "Management", "Networking", "Finding Work"):
            self.assertContains(response, folder_name)
        self.assertEqual(response.content.decode().count(f'href="{reverse("references")}"'), 1)
        self.assertEqual(response.content.decode().count(f'href="{reverse("residencies")}"'), 1)
        self.assertEqual(self.client.get(reverse("residencies")).status_code, 200)

    def test_anonymous_visitor_only_sees_and_can_access_portfolio(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app/home.html")
        self.assertNotContains(response, ">Portfolio</button>", html=False)
        self.assertEqual(
            response.content.decode().count(f'href="{reverse("contact")}"'),
            2,
        )
        for destination in ("resume", "experience", "projects", "courses"):
            self.assertEqual(response.content.decode().count(f'href="{reverse(destination)}"'), 2)
        self.assertEqual(
            response.content.decode().count(f'href="{reverse("portfolio_skills")}"'),
            1,
        )
        for folder_name in ("Management", "Networking", "Finding Work"):
            self.assertNotContains(response, folder_name)
        self.assertEqual(self.client.get(reverse("job_postings")).status_code, 403)
        self.assertEqual(self.client.post(reverse("job_postings")).status_code, 403)
        self.assertEqual(self.client.get(reverse("companies_applied")).status_code, 403)
        self.assertEqual(self.client.get(reverse("references")).status_code, 403)
        self.assertNotContains(response, "Residencies")
        self.assertEqual(self.client.get(reverse("residencies")).status_code, 403)
        self.assertEqual(self.client.get(reverse("contact")).status_code, 200)
        self.assertEqual(self.client.get(reverse("portfolio_skills")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:login")).status_code, 200)

    def test_administrator_keeps_the_home_view(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "app/home.html")

    def test_home_page_uses_the_resume_summary_and_portfolio_links(self) -> None:
        """Verifies the expected behavior."""
        ProfileSetting.objects.create(
            key="resume_summary",
            value="Database-backed professional summary.",
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, "Database-backed professional summary.")
        self.assertContains(
            response,
            'src="/static/app/images/professional_portrait.jpg"',
            html=False,
        )
        self.assertContains(response, "Contact Kessler Computing")
        for destination in ("resume", "experience", "projects", "courses"):
            self.assertContains(
                response,
                f'href="{reverse(destination)}"',
                html=False,
            )
            self.assertEqual(self.client.get(reverse(destination)).status_code, 200)
        self.assertContains(
            response,
            f'href="{reverse("portfolio_skills")}"',
            html=False,
        )
        self.assertEqual(self.client.get(reverse("portfolio_skills")).status_code, 200)

    def test_other_signed_in_user_is_limited_to_portfolio(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.other_user)

        response = self.client.get(reverse("experience"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Portfolio")
        for destination in ("resume", "experience", "projects", "portfolio_skills", "courses", "contact"):
            self.assertEqual(response.content.decode().count(f'href="{reverse(destination)}"'), 1)
        self.assertNotContains(response, "Management")
        self.assertEqual(self.client.get(reverse("skills")).status_code, 403)
        self.assertEqual(self.client.get(reverse("connection_events")).status_code, 403)
        self.assertEqual(self.client.get(reverse("references")).status_code, 403)
        self.assertNotContains(response, "Residencies")
        self.assertEqual(self.client.get(reverse("residencies")).status_code, 403)
        self.assertEqual(self.client.get(reverse("contact")).status_code, 200)


class PortfolioSkillsPageTests(TestCase):
    """Verify the public Skills page and its administrator-only tools."""

    def setUp(self) -> None:
        """Create users used to exercise public and owner-only modes."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="other-user",
            password="test-password",
        )

    def test_presentation_mode_is_a_rating_weighted_word_cloud(self) -> None:
        """Displays only rated skills and scales words by their ratings."""
        Skill.objects.create(name="Python", rating=5)
        Skill.objects.create(name="SQL", rating=2)
        Skill.objects.create(name="Hidden Zero", rating=0)

        response = self.client.get(reverse("portfolio_skills"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["skills_mode"], "presentation")
        self.assertContains(response, "Python")
        self.assertContains(response, "SQL")
        self.assertNotContains(response, "Hidden Zero")
        self.assertContains(response, "--skill-size: 2.8", html=False)
        self.assertContains(response, "--skill-size: 1.45", html=False)
        self.assertNotContains(response, "Application Tools")
        self.assertNotContains(response, "Editing")

    def test_presentation_word_opens_usage_modal_with_public_related_records(self) -> None:
        """Includes the selected skill's public roles, projects, and courses."""
        skill = Skill.objects.create(name="Python", rating=5)
        company = Company.objects.create(name="Example Company")
        public_role = Role.objects.create(
            company=company,
            title="Public Developer",
            start_date=date(2025, 1, 1),
            is_public=True,
        )
        private_role = Role.objects.create(
            company=company,
            title="Private Developer",
            start_date=date(2024, 1, 1),
            is_public=False,
        )
        public_project = Project.objects.create(title="Public Project", is_public=True)
        private_project = Project.objects.create(title="Private Project", is_public=False)
        education = Education.objects.create(
            school=School.objects.create(name="Example University"),
            degree="Master of Science",
        )
        course = Course.objects.create(
            education=education,
            title="Advanced Python",
            code="CS 500",
        )
        public_role.skills.add(skill)
        private_role.skills.add(skill)
        public_project.skills.add(skill)
        private_project.skills.add(skill)
        course.skills.add(skill)

        response = self.client.get(reverse("portfolio_skills"))

        self.assertContains(response, 'data-skill-usage-target="skill-usage-data-', html=False)
        self.assertContains(response, 'id="skill-usage-modal"', html=False)
        self.assertContains(response, "Public Developer")
        self.assertNotContains(response, "Private Developer")
        self.assertContains(response, "Public Project")
        self.assertNotContains(response, "Private Project")
        self.assertContains(response, "CS 500")
        self.assertContains(response, "Advanced Python")

    def test_non_administrator_cannot_enable_application_tools_or_editing(self) -> None:
        """Forces visitors to Presentation mode despite requested mode parameters."""
        Skill.objects.create(name="Python", rating=4)
        self.client.force_login(self.other_user)

        response = self.client.get(reverse("portfolio_skills"), {"mode": "editing"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["skills_mode"], "presentation")
        self.assertNotContains(response, '<form class="portfolio-skill-edit-form"', html=False)

    def test_administrator_editing_mode_uses_the_skills_management_formset(self) -> None:
        """Uses the existing complete Skills management workflow in the tab."""
        skill = Skill.objects.create(name="Python", rating=3)
        self.client.force_login(self.administrator)

        response = self.client.get(reverse("portfolio_skills"), {"mode": "editing"})

        self.assertEqual(response.context["skills_mode"], "editing")
        self.assertContains(response, "Application Tools")
        self.assertContains(response, "Editing")
        self.assertContains(response, "Roles")
        self.assertContains(response, "Projects")
        self.assertContains(response, "Courses")
        self.assertContains(response, "Platforms")
        save_response = self.client.post(
            f"{reverse('portfolio_skills')}?mode=editing",
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": skill.pk,
                "form-0-name": "Python",
                "form-0-type": "Language",
                "form-0-rating": "5",
                "form-0-resume_ready": "on",
                "form-0-updated": "2026-12-13",
            },
        )

        self.assertEqual(save_response.status_code, 302)
        skill.refresh_from_db()
        self.assertEqual(skill.rating, 5)
        self.assertEqual(skill.type, "Language")
        self.assertTrue(skill.resume_ready)

    def test_application_tools_groups_skills_by_type_hidden_by_default(self) -> None:
        """Groups application skills by type with collapsed contents initially."""
        Skill.objects.create(name="Python", type="Language", rating=5)
        Skill.objects.create(name="Django", type="Framework", rating=4)
        self.client.force_login(self.administrator)

        response = self.client.get(
            reverse("portfolio_skills"),
            {"mode": "application_tools"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["skills_mode"], "application_tools")
        self.assertContains(response, "Language")
        self.assertContains(response, "Framework")
        self.assertContains(
            response,
            'class="copy-button skill-type-toggle"',
            html=False,
        )
        self.assertContains(
            response,
            'class="portfolio-skill-type-content hidden"',
            html=False,
        )

    def test_grid_editing_renders_each_skill_once_and_updates_dimensions(self) -> None:
        """Renders every skill in one grid cell and persists a dropped position."""
        skill = Skill.objects.create(
            name="Python",
            type="Language",
            rating=3,
            resume_ready=False,
        )
        self.client.force_login(self.administrator)

        response = self.client.get(
            reverse("portfolio_skills"),
            {"mode": "editing_grid"},
        )

        self.assertEqual(response.context["skills_mode"], "editing_grid")
        self.assertEqual(response.content.decode().count("Python"), 1)
        self.assertContains(response, 'data-skill-grid-cell', html=False)
        self.assertContains(response, 'data-resume-ready="true"', html=False)

        update_response = self.client.post(
            reverse("update_portfolio_skill_grid"),
            data=json.dumps(
                {
                    "skill_id": skill.pk,
                    "rating": 5,
                    "type": "Technology",
                    "resume_ready": True,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(update_response.status_code, 200)
        skill.refresh_from_db()
        self.assertEqual(skill.rating, 5)
        self.assertEqual(skill.type, "Technology")
        self.assertTrue(skill.resume_ready)

    def test_non_administrator_cannot_update_grid_skills(self) -> None:
        """Rejects direct grid-update requests from a non-administrator."""
        skill = Skill.objects.create(name="Python", rating=3)
        self.client.force_login(self.other_user)

        response = self.client.post(
            reverse("update_portfolio_skill_grid"),
            data=json.dumps(
                {
                    "skill_id": skill.pk,
                    "rating": 5,
                    "type": "Language",
                    "resume_ready": True,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        skill.refresh_from_db()
        self.assertEqual(skill.rating, 3)


class DjangoAdminAccessTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
            is_staff=True,
            is_superuser=True,
        )
        self.other_staff_user = user_model.objects.create_user(
            username="other-staff-user",
            password="test-password",
            is_staff=True,
        )

    def test_anonymous_admin_request_redirects_to_login_without_data(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(reverse("admin:index"))

        self.assertRedirects(
            response,
            f"{reverse('admin:login')}?next=%2Fadmin%2F",
            fetch_redirect_response=False,
        )

    def test_configured_administrator_can_open_admin_and_sees_admin_link(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        admin_response = self.client.get(reverse("admin:index"))
        navigation_response = self.client.get(reverse("job_postings"))

        self.assertEqual(admin_response.status_code, 200)
        self.assertContains(navigation_response, f'href="{reverse("admin:index")}"', html=False)

    def test_other_staff_user_cannot_open_admin_or_see_admin_link(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.other_staff_user)

        admin_response = self.client.get(reverse("admin:index"))
        resume_response = self.client.get(reverse("resume"))

        self.assertEqual(admin_response.status_code, 403)
        self.assertNotContains(resume_response, f'href="{reverse("admin:index")}"', html=False)

    def test_admin_logout_redirects_to_public_home_and_clears_session(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        response = self.client.post(reverse("admin:logout"))

        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        home_response = self.client.get(reverse("home"))
        self.assertEqual(home_response.status_code, 200)
        self.assertNotContains(home_response, "Portfolio")
        for destination in ("resume", "experience", "projects", "courses"):
            self.assertEqual(home_response.content.decode().count(f'href="{reverse(destination)}"'), 1)
        self.assertNotContains(home_response, f'href="{reverse("admin:index")}"', html=False)


class ResumeContactAccessTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="resume-visitor",
            password="test-password",
        )
        ProfileSetting.objects.bulk_create(
            [
                ProfileSetting(key="location", value="Private Resume Location"),
                ProfileSetting(key="email", value="private.resume@example.com"),
                ProfileSetting(key="phone", value="555-0100"),
            ]
        )

    def test_administrator_can_use_the_contact_toggle(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        response = self.client.get(reverse("resume"))

        self.assertContains(response, 'id="contact-mode-toggle"', html=False)
        self.assertContains(response, "Private Resume Location")
        self.assertContains(response, "private.resume@example.com")
        self.assertContains(response, "555-0100")

    def test_anonymous_visitor_cannot_receive_contact_information(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(f"{reverse('resume')}?contact=1")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="contact-mode-toggle"', html=False)
        self.assertNotContains(response, "Private Resume Location")
        self.assertNotContains(response, "private.resume@example.com")
        self.assertNotContains(response, "555-0100")
        self.assertNotIn("location", response.context["profile"])
        self.assertNotIn("email", response.context["profile"])
        self.assertNotIn("phone", response.context["profile"])
        for destination in ("experience", "projects", "courses"):
            self.assertEqual(response.content.decode().count(f'href="{reverse(destination)}"'), 2)
        self.assertEqual(response.content.decode().count("More Details"), 4)
        self.assertContains(response, ".resume-more-details-button", html=False)
        self.assertContains(
            response,
            f'href="{reverse("portfolio_skills")}"',
            html=False,
        )

    def test_other_signed_in_user_cannot_receive_contact_information(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.other_user)

        response = self.client.get(f"{reverse('resume')}?contact=true")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="contact-mode-toggle"', html=False)
        self.assertNotContains(response, "private.resume@example.com")
        self.assertNotIn("email", response.context["profile"])


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_HOST_USER="personal@example.com",
    EMAIL_HOST_PASSWORD="smtp-app-password",
    BUSINESS_CONTACT_EMAIL="business@example.com",
    DEFAULT_FROM_EMAIL="personal@example.com",
)
class BusinessContactPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        cache.clear()

    def _valid_submission(self, **overrides: Any) -> Any:
        """Executes this callable."""
        data = {
            "name": "Taylor Visitor",
            "email": "taylor@example.com",
            "subject": "Website project",
            "message": "I would like to discuss a new business website.",
        }
        data.update(overrides)
        return self.client.post(reverse("contact"), data)

    def test_anonymous_visitor_can_access_contact_page(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(reverse("contact"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kessler Computing")
        self.assertContains(response, "Need a website for your business?")
        self.assertContains(response, f'href="{reverse("contact")}"', html=False)

    def test_non_administrator_can_access_contact_page(self) -> None:
        """Verifies the expected behavior."""
        visitor = get_user_model().objects.create_user(
            username="contact-visitor",
            password="test-password",
        )
        self.client.force_login(visitor)

        response = self.client.get(reverse("contact"))

        self.assertEqual(response.status_code, 200)

    def test_valid_submission_sends_business_inquiry_with_reply_to(self) -> None:
        """Verifies the expected behavior."""
        response = self._valid_submission()

        self.assertRedirects(response, reverse("contact"), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["business@example.com"])
        self.assertEqual(email.from_email, "personal@example.com")
        self.assertEqual(email.reply_to, ["taylor@example.com"])
        self.assertEqual(email.subject, "Kessler Computing inquiry: Website project")
        self.assertIn("Taylor Visitor", email.body)
        self.assertIn("taylor@example.com", email.body)

    def test_invalid_submission_does_not_send_email(self) -> None:
        """Verifies the expected behavior."""
        response = self._valid_submission(email="not-an-email")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid email address.")
        self.assertEqual(mail.outbox, [])

    def test_honeypot_submission_does_not_send_email(self) -> None:
        """Verifies the expected behavior."""
        response = self._valid_submission(website="https://spam.example.com")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unable to submit this inquiry.")
        self.assertEqual(mail.outbox, [])

    @patch("app.views.EmailMessage.send", return_value=0)
    def test_delivery_failure_does_not_show_success_message(self, send_mock: Any) -> None:
        """Verifies the expected behavior."""
        response = self._valid_submission(follow=True)

        send_mock.assert_called_once()
        self.assertContains(
            response,
            "The inquiry could not be sent at this time. Please try again later.",
        )
        self.assertNotContains(response, "Your inquiry has been sent.")

    @override_settings(
        EMAIL_HOST_USER="",
        EMAIL_HOST_PASSWORD="",
        BUSINESS_CONTACT_EMAIL="",
    )
    def test_missing_smtp_configuration_is_handled_without_delivery(self) -> None:
        """Verifies the expected behavior."""
        response = self._valid_submission(follow=True)

        self.assertContains(
            response,
            "The inquiry could not be sent at this time. Please try again later.",
        )
        self.assertNotContains(response, "Your inquiry has been sent.")
        self.assertEqual(mail.outbox, [])

    def test_submission_rate_limit_blocks_additional_delivery(self) -> None:
        """Verifies the expected behavior."""
        for _ in range(5):
            self._valid_submission()

        response = self._valid_submission()

        self.assertEqual(len(mail.outbox), 5)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Too many inquiries were submitted")


class ResumeRoleDisplayTests(TestCase):
    def test_resume_shows_only_the_resume_summary(self) -> None:
        """Verifies the expected behavior."""
        ProfileSetting.objects.bulk_create(
            [
                ProfileSetting(key="resume_summary", value="Resume summary text."),
                ProfileSetting(key="platform_summary", value="Platform summary text."),
            ]
        )

        response = self.client.get(reverse("resume"))

        self.assertContains(response, "Resume summary text.")
        self.assertNotContains(response, "Platform summary text.")
        self.assertNotContains(response, 'id="summary-view-select"', html=False)

    def test_resume_hides_role_descriptions_but_shows_responsibilities(self) -> None:
        """Verifies the expected behavior."""
        role = Role.objects.create(
            company=Company.objects.create(name="Example Co"),
            title="Data Engineer",
            start_date=date(2024, 1, 1),
            short_term=True,
            description="Hidden role description.",
            github_url="https://github.com/example/role",
            live_url="https://role.example.com",
        )
        RoleTask.objects.create(
            role=role,
            description="Visible responsibility.",
        )

        response = self.client.get(reverse("resume"))

        self.assertNotContains(response, "Hidden role description.")
        self.assertContains(response, "Visible responsibility.")
        self.assertContains(response, "Data Engineer [Short-term]")
        self.assertContains(
            response,
            'href="https://ian-kessler-career.onrender.com/">Website</a>',
            html=False,
        )
        self.assertContains(response, 'href="https://github.com/example/role">[GitHub]</a>', html=False)
        self.assertContains(response, 'href="https://role.example.com">[Live]</a>', html=False)

    def test_resume_displays_only_resume_ready_projects(self) -> None:
        """Shows projects based solely on their resume-ready setting."""
        resume_project = Project.objects.create(
            title="Resume Ready Project",
            resume_ready=True,
            is_public=False,
        )
        Project.objects.create(
            title="Public but Not Resume Ready Project",
            resume_ready=False,
            is_public=True,
        )

        response = self.client.get(reverse("resume"))

        self.assertContains(response, resume_project.title)
        self.assertNotContains(response, "Public but Not Resume Ready Project")


class ExperienceDisplayModeTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="experience-visitor",
            password="test-password",
        )
        company = Company.objects.create(
            name="Public Company",
            website="https://public-company.example.com",
        )
        self.public_role = Role.objects.create(
            company=company,
            title="Public Engineer",
            start_date=date(2024, 1, 1),
            end_date=date(2025, 1, 1),
            short_term=True,
            description="Built reliable systems.",
            is_public=True,
        )
        RoleTask.objects.create(
            role=self.public_role,
            description="Delivered a public accomplishment.",
        )
        self.private_role = Role.objects.create(
            company=company,
            title="Private Role",
            start_date=date(2023, 1, 1),
            is_public=False,
        )

    def test_administrator_can_switch_and_remember_application_tools_mode(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        presentation_response = self.client.get(reverse("experience"))
        tools_response = self.client.get(
            reverse("experience"),
            {"mode": "application_tools"},
        )
        remembered_response = self.client.get(reverse("experience"))

        self.assertEqual(presentation_response.context["experience_mode"], "presentation")
        self.assertContains(presentation_response, "Responsibilities")
        self.assertContains(presentation_response, "Public Engineer [Short-term]")
        self.assertContains(
            presentation_response,
            'href="https://public-company.example.com"',
            html=False,
        )
        self.assertNotContains(presentation_response, "Copy All")
        self.assertContains(presentation_response, "Presentation")
        self.assertContains(presentation_response, "Application Tools")
        self.assertEqual(tools_response.context["experience_mode"], "application_tools")
        self.assertContains(tools_response, "Copy All")
        self.assertTrue(hasattr(list(tools_response.context["roles"])[0], "copy_payload"))
        self.assertEqual(remembered_response.context["experience_mode"], "application_tools")

    def test_anonymous_visitor_is_forced_to_public_presentation_mode(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(
            reverse("experience"),
            {"mode": "application_tools"},
        )

        self.assertEqual(response.context["experience_mode"], "presentation")
        self.assertContains(response, "Public Engineer")
        self.assertNotContains(response, "Private Role")
        self.assertNotContains(response, "Application Tools")
        self.assertNotContains(response, "Copy All")
        self.assertFalse(hasattr(list(response.context["roles"])[0], "copy_payload"))

    def test_other_signed_in_user_is_forced_to_public_presentation_mode(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.other_user)

        response = self.client.get(
            reverse("experience"),
            {"mode": "application_tools"},
        )

        self.assertEqual(response.context["experience_mode"], "presentation")
        self.assertContains(response, "Public Engineer")
        self.assertNotContains(response, "Private Role")
        self.assertNotContains(response, "Application Tools")
        self.assertNotContains(response, "role-all-", html=False)


class ExperienceEditingTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="experience-editor-visitor",
            password="test-password",
        )
        self.company = Company.objects.create(name="Editing Company")
        self.role = Role.objects.create(
            company=self.company,
            title="Original Title",
            start_date=date(2024, 1, 1),
            description="Original description.",
            is_public=True,
        )
        self.task = RoleTask.objects.create(
            role=self.role,
            description="Original responsibility.",
        )
        self.other_task = RoleTask.objects.create(
            role=self.role,
            description="Second responsibility.",
            sort_order=1,
        )
        self.skill = Skill.objects.create(name="Python", type="Language")
        self.other_skill = Skill.objects.create(name="SQL", type="Language")
        self.role.skills.add(self.skill)

    def test_administrator_can_edit_and_save_individual_sections(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        self.assertFalse(self.role.short_term)

        editing_response = self.client.get(reverse("experience"), {"mode": "editing"})
        core_response = self.client.post(
            reverse("save_experience_role_section", args=[self.role.pk, "core"]),
            {
                f"role-{self.role.pk}-core-title": "Updated Title",
                f"role-{self.role.pk}-core-company": self.company.pk,
                f"role-{self.role.pk}-core-start_date": "2024-01-01",
                f"role-{self.role.pk}-core-end_date": "",
                f"role-{self.role.pk}-core-short_term": "on",
                f"role-{self.role.pk}-core-is_public": "on",
            },
        )
        skills_response = self.client.post(
            reverse("save_experience_role_section", args=[self.role.pk, "skills"]),
            {f"role-{self.role.pk}-skills-skills": [self.other_skill.pk]},
        )
        task_response = self.client.post(
            reverse("save_experience_role_tasks", args=[self.role.pk]),
            {
                f"role-{self.role.pk}-tasks-TOTAL_FORMS": "2",
                f"role-{self.role.pk}-tasks-INITIAL_FORMS": "2",
                f"role-{self.role.pk}-tasks-MIN_NUM_FORMS": "0",
                f"role-{self.role.pk}-tasks-MAX_NUM_FORMS": "1000",
                f"role-{self.role.pk}-tasks-0-id": self.task.pk,
                f"role-{self.role.pk}-tasks-0-description": "Updated responsibility.",
                f"role-{self.role.pk}-tasks-0-resume_ready": "on",
                f"role-{self.role.pk}-tasks-0-ORDER": "2",
                f"role-{self.role.pk}-tasks-1-id": self.other_task.pk,
                f"role-{self.role.pk}-tasks-1-description": "Second responsibility.",
                f"role-{self.role.pk}-tasks-1-ORDER": "1",
            },
        )

        self.assertEqual(editing_response.context["experience_mode"], "editing")
        self.assertContains(editing_response, "Save Role Details")
        self.assertContains(editing_response, "Save Role Tasks")
        self.assertNotContains(editing_response, "Save Responsibility")
        self.assertContains(editing_response, "Skills in Role")
        self.assertContains(editing_response, "Skills Not in Role")
        self.assertContains(editing_response, 'draggable="true"', html=False)
        self.assertContains(editing_response, self.skill.name)
        self.assertContains(editing_response, self.other_skill.name)
        self.assertContains(editing_response, "Discard unsaved Experience changes?")
        self.assertJSONEqual(core_response.content, {"message": "Changes saved."})
        self.assertJSONEqual(skills_response.content, {"message": "Changes saved."})
        self.assertJSONEqual(task_response.content, {"message": "Role tasks saved."})
        self.role.refresh_from_db()
        self.task.refresh_from_db()
        self.assertEqual(self.role.title, "Updated Title")
        self.assertTrue(self.role.short_term)
        self.assertEqual(self.role.description, "Original description.")
        self.assertEqual(list(self.role.skills.all()), [self.other_skill])
        self.assertEqual(self.task.description, "Updated responsibility.")
        self.assertTrue(self.task.resume_ready)
        self.assertEqual(self.task.sort_order, 1)
        self.assertEqual(
            list(self.role.tasks.order_by("sort_order", "pk")),
            [self.other_task, self.task],
        )

    def test_invalid_role_section_returns_errors_without_saving(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        response = self.client.post(
            reverse("save_experience_role_section", args=[self.role.pk, "core"]),
            {
                f"role-{self.role.pk}-core-title": "Invalid Update",
                f"role-{self.role.pk}-core-company": self.company.pk,
                f"role-{self.role.pk}-core-start_date": "2024-01-01",
                f"role-{self.role.pk}-core-end_date": "2023-01-01",
                f"role-{self.role.pk}-core-is_public": "on",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("end_date", response.json()["errors"])
        self.role.refresh_from_db()
        self.assertEqual(self.role.title, "Original Title")

    def test_non_owner_cannot_enable_or_save_editing_mode(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.other_user)

        page_response = self.client.get(reverse("experience"), {"mode": "editing"})
        save_response = self.client.post(
            reverse("save_experience_role_section", args=[self.role.pk, "core"]),
            {},
        )

        self.assertEqual(page_response.context["experience_mode"], "presentation")
        self.assertNotContains(page_response, "Save Role Details")
        self.assertEqual(save_response.status_code, 403)

    def test_edit_endpoint_requires_csrf_token(self) -> None:
        """Verifies the expected behavior."""
        secure_client = Client(enforce_csrf_checks=True)
        secure_client.force_login(self.administrator)

        response = secure_client.post(
            reverse("save_experience_role_section", args=[self.role.pk, "core"]),
            {},
        )

        self.assertEqual(response.status_code, 403)


class ProjectDisplayModeTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="project-visitor",
            password="test-password",
        )
        self.public_project = Project.objects.create(
            title="Public Project",
            short_description="A public project summary.",
            start_date=date(2025, 1, 1),
            is_public=True,
        )
        self.private_project = Project.objects.create(
            title="Private Project",
            is_public=False,
        )
        self.skill = Skill.objects.create(name="Python", type="Language")
        self.other_skill = Skill.objects.create(name="SQL", type="Language")
        self.public_project.skills.add(self.skill)
        self.first_task = ProjectTask.objects.create(
            project=self.public_project,
            description="First project task.",
        )
        self.second_task = ProjectTask.objects.create(
            project=self.public_project,
            description="Second project task.",
            sort_order=1,
        )

    def test_administrator_defaults_to_tools_and_can_switch_modes(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        tools_response = self.client.get(reverse("projects"))
        presentation_response = self.client.get(
            reverse("projects"),
            {"mode": "presentation"},
        )
        editing_response = self.client.get(
            reverse("projects"),
            {"mode": "editing"},
        )

        self.assertEqual(tools_response.context["projects_mode"], "application_tools")
        self.assertContains(tools_response, "Copy All")
        self.assertNotContains(tools_response, self.private_project.title)
        self.assertEqual(presentation_response.context["projects_mode"], "presentation")
        self.assertNotContains(presentation_response, "Copy All")
        self.assertNotContains(presentation_response, self.private_project.title)
        self.assertEqual(editing_response.context["projects_mode"], "editing")
        self.assertContains(editing_response, "Save Project Details")
        self.assertContains(editing_response, "Save Project Tasks")
        self.assertContains(editing_response, "Add Project Task")
        self.assertContains(editing_response, "Save Project Order")
        self.assertContains(editing_response, "Drag to reorder")
        self.assertContains(editing_response, "Skills in Project")
        self.assertContains(editing_response, 'draggable="true"', html=False)
        self.assertNotContains(editing_response, "Sort order")

    def test_public_users_are_forced_to_presentation_mode(self) -> None:
        """Verifies the expected behavior."""
        anonymous_response = self.client.get(
            reverse("projects"),
            {"mode": "editing"},
        )
        self.client.force_login(self.other_user)
        signed_in_response = self.client.get(
            reverse("projects"),
            {"mode": "application_tools"},
        )

        for response in (anonymous_response, signed_in_response):
            self.assertEqual(response.context["projects_mode"], "presentation")
            self.assertContains(response, "Public Project")
            self.assertNotContains(response, "Private Project")
            self.assertNotContains(response, "Application Tools")
            self.assertNotContains(response, "Save Project Details")

    def test_public_project_er_diagram_is_linked_and_available_to_visitors(self) -> None:
        """Verifies that public diagrams are linked and publicly rendered."""
        self.public_project.mermaid_er_diagram = "erDiagram\n    PROJECT {\n        bigint id PK\n    }"
        self.public_project.save(update_fields=["mermaid_er_diagram"])

        projects_response = self.client.get(reverse("projects"))
        diagram_url = reverse("project_er_diagram", args=[self.public_project.pk])
        diagram_response = self.client.get(diagram_url)

        self.assertContains(projects_response, f'href="{diagram_url}"', html=False)
        self.assertContains(projects_response, "E/R Diagram")
        self.assertEqual(diagram_response.status_code, 200)
        self.assertContains(diagram_response, self.public_project.title)
        self.assertContains(diagram_response, "Back to Projects")
        self.assertContains(diagram_response, "erDiagram")
        self.assertContains(diagram_response, 'id="er-diagram-zoom-in"', html=False)
        self.assertContains(diagram_response, 'id="er-diagram-zoom-out"', html=False)
        self.assertContains(diagram_response, 'id="er-diagram-reset-zoom"', html=False)
        self.assertContains(diagram_response, 'id="er-diagram-zoom-level"', html=False)
        self.assertContains(diagram_response, "setPointerCapture", html=False)
        self.assertContains(diagram_response, "is-panning", html=False)

    def test_public_project_er_diagram_returns_404_when_unavailable(self) -> None:
        """Verifies that private or missing diagrams remain unavailable publicly."""
        self.private_project.mermaid_er_diagram = "erDiagram\n    PRIVATE {\n        bigint id PK\n    }"
        self.private_project.save(update_fields=["mermaid_er_diagram"])

        private_response = self.client.get(
            reverse("project_er_diagram", args=[self.private_project.pk])
        )
        missing_response = self.client.get(
            reverse("project_er_diagram", args=[self.public_project.pk])
        )

        self.assertEqual(private_response.status_code, 404)
        self.assertEqual(missing_response.status_code, 404)

    def test_project_site_map_links_render_each_projects_own_map(self) -> None:
        """Links each public project to its own public sitemap source."""
        self.public_project.mermaid_site_map = "flowchart TD\n    CAREER[Career Site]"
        self.public_project.save(update_fields=["mermaid_site_map"])
        event_planner_project = Project.objects.create(
            title="Tabletop Event Planning Application",
            is_public=True,
            mermaid_site_map="flowchart TD\n    PLANNER[Event Planner Site]",
        )

        projects_response = self.client.get(reverse("projects"))
        career_site_map_url = reverse("project_site_map", args=[self.public_project.pk])
        event_site_map_url = reverse("project_site_map", args=[event_planner_project.pk])
        career_response = self.client.get(career_site_map_url)
        event_response = self.client.get(event_site_map_url)

        self.assertNotEqual(career_site_map_url, event_site_map_url)
        self.assertContains(projects_response, f'href="{career_site_map_url}"', html=False)
        self.assertContains(projects_response, f'href="{event_site_map_url}"', html=False)
        self.assertContains(career_response, "CAREER[Career Site]", html=False)
        self.assertNotContains(career_response, "PLANNER[Event Planner Site]", html=False)
        self.assertContains(event_response, "PLANNER[Event Planner Site]", html=False)
        self.assertNotContains(event_response, "CAREER[Career Site]", html=False)

    def test_project_site_map_returns_404_when_unavailable_to_visitors(self) -> None:
        """Keeps private and empty project sitemaps unavailable publicly."""
        self.private_project.mermaid_site_map = "flowchart TD\n    PRIVATE[Private Site]"
        self.private_project.save(update_fields=["mermaid_site_map"])

        private_response = self.client.get(
            reverse("project_site_map", args=[self.private_project.pk])
        )
        missing_response = self.client.get(
            reverse("project_site_map", args=[self.public_project.pk])
        )

        self.assertEqual(private_response.status_code, 404)
        self.assertEqual(missing_response.status_code, 404)

    def test_career_project_site_map_uses_the_complete_existing_flowchart(self) -> None:
        """Keeps the Career project on its detailed sitemap rather than a summary."""
        self.public_project.github_url = "https://github.com/CategorIAN/Career"
        self.public_project.mermaid_site_map = "flowchart TD\n    SUMMARY[Short summary]"
        self.public_project.save(update_fields=["github_url", "mermaid_site_map"])

        response = self.client.get(
            reverse("project_site_map", args=[self.public_project.pk])
        )

        self.assertContains(response, "Career Site Flowchart")
        self.assertContains(response, "Public pages and their actual links")
        self.assertNotContains(response, "SUMMARY[Short summary]", html=False)

    def test_event_planner_site_map_seed_contains_detailed_workflows(self) -> None:
        """Seeds the Event Planner with its complete navigation and action map."""
        from importlib import import_module
        from django.apps import apps as django_apps

        event_planner_project = Project.objects.create(
            title="Tabletop Event Planning Application",
            github_url="https://github.com/CategorIAN/Event_Planning",
            is_public=True,
        )
        migration = import_module("app.migrations.0071_expand_event_planner_site_map")

        migration.expand_event_planner_site_map(django_apps, None)
        event_planner_project.refresh_from_db()
        response = self.client.get(
            reverse("project_site_map", args=[event_planner_project.pk])
        )

        self.assertIn("subgraph EventWorkflow", event_planner_project.mermaid_site_map)
        self.assertIn("Sync Google Form Responses", event_planner_project.mermaid_site_map)
        self.assertIn("Request Survey Update", event_planner_project.mermaid_site_map)
        self.assertContains(response, "subgraph EventWorkflow", html=False)

    def test_optimization_lab_site_map_seed_renders_algorithm_workflows(self) -> None:
        """Seeds the Optimization Lab with its visualization and API workflows."""
        from importlib import import_module
        from django.apps import apps as django_apps

        optimization_lab = Project.objects.create(
            title="Optimization Lab",
            github_url="https://github.com/CategorIAN/optimization-lab",
            is_public=True,
        )
        migration = import_module("app.migrations.0072_populate_optimization_lab_site_map")

        migration.populate_optimization_lab_site_map(django_apps, None)
        optimization_lab.refresh_from_db()
        response = self.client.get(reverse("project_site_map", args=[optimization_lab.pk]))

        self.assertIn("subgraph SegmentedLeastSquares", optimization_lab.mermaid_site_map)
        self.assertIn("POST API maximum flow trace", optimization_lab.mermaid_site_map)
        self.assertIn("Deep Q Learning and Held Karp comparison", optimization_lab.mermaid_site_map)
        self.assertContains(response, "subgraph TravelingSalesman", html=False)

    def test_owner_can_save_project_sections_and_reordered_tasks(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        core_response = self.client.post(
            reverse("save_project_section", args=[self.public_project.pk, "core"]),
            {
                f"project-{self.public_project.pk}-core-title": "Updated Project",
                f"project-{self.public_project.pk}-core-start_date": "2025-01-01",
                f"project-{self.public_project.pk}-core-end_date": "",
                f"project-{self.public_project.pk}-core-resume_ready": "on",
                f"project-{self.public_project.pk}-core-is_public": "on",
            },
        )
        skills_response = self.client.post(
            reverse("save_project_section", args=[self.public_project.pk, "skills"]),
            {f"project-{self.public_project.pk}-skills-skills": [self.other_skill.pk]},
        )
        tasks_response = self.client.post(
            reverse("save_project_tasks", args=[self.public_project.pk]),
            {
                f"project-{self.public_project.pk}-tasks-TOTAL_FORMS": "2",
                f"project-{self.public_project.pk}-tasks-INITIAL_FORMS": "2",
                f"project-{self.public_project.pk}-tasks-MIN_NUM_FORMS": "0",
                f"project-{self.public_project.pk}-tasks-MAX_NUM_FORMS": "1000",
                f"project-{self.public_project.pk}-tasks-0-id": self.first_task.pk,
                f"project-{self.public_project.pk}-tasks-0-description": "Updated first task.",
                f"project-{self.public_project.pk}-tasks-0-ORDER": "2",
                f"project-{self.public_project.pk}-tasks-1-id": self.second_task.pk,
                f"project-{self.public_project.pk}-tasks-1-description": "Second project task.",
                f"project-{self.public_project.pk}-tasks-1-ORDER": "1",
            },
        )
        invalid_order_response = self.client.post(
            reverse("save_project_order"),
            {"project_ids": [self.public_project.pk]},
        )
        order_response = self.client.post(
            reverse("save_project_order"),
            {"project_ids": [self.private_project.pk, self.public_project.pk]},
        )

        self.assertJSONEqual(core_response.content, {"message": "Changes saved."})
        self.assertJSONEqual(skills_response.content, {"message": "Changes saved."})
        self.assertJSONEqual(tasks_response.content, {"message": "Project tasks saved."})
        self.assertEqual(invalid_order_response.status_code, 400)
        self.assertJSONEqual(order_response.content, {"message": "Project order saved."})
        self.public_project.refresh_from_db()
        self.first_task.refresh_from_db()
        self.assertEqual(self.public_project.title, "Updated Project")
        self.assertEqual(self.public_project.sort_order, 1)
        self.private_project.refresh_from_db()
        self.assertEqual(self.private_project.sort_order, 0)
        self.assertEqual(list(self.public_project.skills.all()), [self.other_skill])
        self.assertEqual(self.first_task.sort_order, 1)
        self.assertEqual(
            list(self.public_project.tasks.order_by("sort_order", "pk")),
            [self.second_task, self.first_task],
        )

    def test_owner_can_add_project_task(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        prefix = f"project-{self.public_project.pk}-tasks"

        response = self.client.post(
            reverse("save_project_tasks", args=[self.public_project.pk]),
            {
                f"{prefix}-TOTAL_FORMS": "3",
                f"{prefix}-INITIAL_FORMS": "2",
                f"{prefix}-MIN_NUM_FORMS": "0",
                f"{prefix}-MAX_NUM_FORMS": "1000",
                f"{prefix}-0-id": self.first_task.pk,
                f"{prefix}-0-description": self.first_task.description,
                f"{prefix}-0-ORDER": "1",
                f"{prefix}-1-id": self.second_task.pk,
                f"{prefix}-1-description": self.second_task.description,
                f"{prefix}-1-ORDER": "2",
                f"{prefix}-2-description": "Created from the editing view.",
                f"{prefix}-2-resume_ready": "on",
                f"{prefix}-2-ORDER": "3",
            },
        )

        self.assertJSONEqual(response.content, {"message": "Project tasks saved."})
        created_task = ProjectTask.objects.get(
            project=self.public_project,
            description="Created from the editing view.",
        )
        self.assertTrue(created_task.resume_ready)
        self.assertEqual(created_task.sort_order, 2)


class ProjectManagementTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="project-manager-visitor",
            password="test-password",
        )
        self.project = Project.objects.create(title="Career App", toggl_tag_name="Career App")

    def test_management_endpoints_require_career_administrator(self) -> None:
        """Verifies the expected behavior."""
        for client in (self.client, Client()):
            self.assertEqual(client.get(reverse("project_management")).status_code, 403)
            self.assertEqual(
                client.post(reverse("project_management"), {"action": "save_checklist"}).status_code,
                403,
            )
            self.assertEqual(client.post(reverse("sync_toggl")).status_code, 403)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(reverse("project_management")).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("project_management"), {"action": "save_checklist"}).status_code,
            403,
        )
        self.assertEqual(self.client.post(reverse("sync_toggl")).status_code, 403)
        self.client.force_login(self.administrator)
        response = self.client.get(reverse("project_management"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Project Management")
        self.assertContains(response, "Search Project")
        self.assertNotContains(response, 'name="project-')
        self.assertNotContains(self.client.get(reverse("projects")), "Toggl Sync")

        selected_response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )
        self.assertContains(selected_response, "Career App")
        self.assertEqual(selected_response.content.decode().count(">Sync Toggl</button>"), 1)
        self.assertContains(
            selected_response,
            f'name="days_back" type="number" min="1" step="1" value="{settings.TOGGL_IMPORT_DAYS}"',
            html=False,
        )
        self.assertContains(selected_response, 'class="project-management-edit"', html=False)
        self.assertContains(selected_response, "Edit Career App")
        self.assertContains(
            selected_response,
            f'id="project-management-edit-modal-{self.project.pk}"',
            html=False,
        )
        self.assertContains(selected_response, ">Save</button>", html=False)
        self.assertContains(selected_response, "Weight")
        self.assertContains(selected_response, "Active")
        self.assertContains(selected_response, "Tag Name")
        self.assertContains(selected_response, 'style="width: 10rem;"', html=False)
        self.assertNotContains(selected_response, ">Cancel</button>", html=False)
        self.assertContains(selected_response, 'autocomplete="off"', html=False)
        self.assertContains(selected_response, 'data-lpignore="true"', html=False)
        self.assertContains(selected_response, 'data-dashlane-ignore="true"', html=False)
        self.assertContains(selected_response, 'data-dashlane-autofill="false"', html=False)
        self.assertContains(
            selected_response,
            'data-dashlane-disabled-on-field="true"',
            html=False,
        )
        self.assertNotContains(selected_response, "Toggl tag:")
        self.assertContains(selected_response, "Total:")
        self.assertNotContains(selected_response, "Target share:")
        self.assertContains(selected_response, "Toggl Track")
        self.assertContains(selected_response, "Checklist")
        self.assertContains(selected_response, "<th>Name</th>", html=False)
        self.assertContains(selected_response, "<th>Notes</th>", html=False)
        self.assertContains(selected_response, "<th>Updated</th>", html=False)
        self.assertContains(selected_response, "<th>Update Due</th>", html=False)
        self.assertContains(selected_response, "<th>Archive</th>", html=False)
        self.assertNotContains(selected_response, "<th>Guidance</th>", html=False)
        self.assertNotContains(selected_response, "<th>Update</th>", html=False)
        self.assertContains(selected_response, 'class="project-checklist-modal-open"', html=False)
        self.assertContains(selected_response, 'class="project-checklist-archive-toggle"', html=False)
        self.assertContains(selected_response, 'name="archived"', html=False)
        self.assertNotContains(selected_response, "<tr><form", html=False)
        self.assertContains(selected_response, "Notes")
        self.assertContains(selected_response, "Updated")
        self.assertContains(selected_response, "Not completed yet")
        self.assertContains(selected_response, "Save notes")
        self.assertNotContains(selected_response, "Update now")
        self.assertNotContains(selected_response, "Evidence URL")
        self.assertContains(selected_response, "Action Items")
        self.assertNotContains(selected_response, "Activity categories:")
        self.assertNotContains(selected_response, "Four-Week Activity Breakdown")
        self.assertNotContains(selected_response, "No Toggl project")
        self.assertContains(
            selected_response,
            f'id="toggl-track-{self.project.pk}" hidden',
            html=False,
        )
        self.assertContains(
            selected_response,
            f'id="checklist-{self.project.pk}" hidden',
            html=False,
        )
        content = selected_response.content.decode()
        toggl_section_index = content.index(f'id="toggl-track-{self.project.pk}"')
        allocation_weight_index = content.index(
            f'name="project-{self.project.pk}-allocation_weight"'
        )
        is_active_index = content.index(f'name="project-{self.project.pk}-is_active"')
        tag_name_index = content.index(f'name="project-{self.project.pk}-toggl_tag_name"')
        checklist_section_index = content.index(f'id="checklist-{self.project.pk}"')
        self.assertLess(toggl_section_index, allocation_weight_index)
        self.assertLess(toggl_section_index, is_active_index)
        self.assertLess(toggl_section_index, tag_name_index)
        self.assertLess(tag_name_index, checklist_section_index)

        with patch(
            "app.views.sync_toggl_time_entries",
            return_value=SimpleNamespace(created=0, updated=0, ambiguous=0, running=0),
        ) as sync_toggl_time_entries_mock:
            sync_response = self.client.post(
                reverse("sync_toggl"),
                {
                    "inactive": "1",
                    "selected_project_id": self.project.pk,
                    "days_back": "30",
                },
            )
        sync_toggl_time_entries_mock.assert_called_once_with(days_back=30)
        self.assertRedirects(
            sync_response,
            f"{reverse('project_management')}?inactive=1&project_id={self.project.pk}",
            fetch_redirect_response=False,
        )

        with patch("app.views.sync_toggl_time_entries") as invalid_sync_mock:
            invalid_sync_response = self.client.post(
                reverse("sync_toggl"),
                {
                    "inactive": "1",
                    "selected_project_id": self.project.pk,
                    "days_back": "0",
                },
                follow=True,
            )
        invalid_sync_mock.assert_not_called()
        self.assertContains(
            invalid_sync_response,
            "Days back must be a positive whole number.",
        )

    def test_checklist_response_save_and_clear_completion_date(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        item = ChecklistItem.objects.create(name="Custom Standard")
        response = self.client.post(
            reverse("project_management"),
            {
                "action": "save_checklist",
                "project_id": self.project.pk,
                "checklist_item_id": item.pk,
                f"checklist-{item.pk}-notes": "Needs a README.",
                f"checklist-{item.pk}-updated_at": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        checklist = ProjectChecklist.objects.get(project=self.project, checklist_item=item)
        self.assertIsNone(checklist.updated_at)
        self.client.post(
            reverse("project_management"),
            {
                "action": "save_checklist",
                "project_id": self.project.pk,
                "checklist_item_id": item.pk,
                f"checklist-{item.pk}-notes": "Verified.",
                f"checklist-{item.pk}-updated_at": timezone.localdate().isoformat(),
            },
        )
        checklist.refresh_from_db()
        self.assertEqual(checklist.updated_at, timezone.localdate())
        self.assertFalse(review_is_due(checklist))
        checklist.updated_at = timezone.localdate() - timedelta(days=1)
        checklist_item = checklist.checklist_item
        checklist_item.review_interval_days = 1
        checklist_item.save(update_fields=["review_interval_days"])
        checklist.save(update_fields=["updated_at"])
        self.assertTrue(review_is_due(checklist))
        self.client.post(
            reverse("project_management"),
            {
                "action": "save_checklist",
                "project_id": self.project.pk,
                "checklist_item_id": item.pk,
                f"checklist-{item.pk}-notes": "Cleared completion date.",
                f"checklist-{item.pk}-updated_at": "",
            },
        )
        checklist.refresh_from_db()
        self.assertIsNone(checklist.updated_at)
        self.assertEqual(checklist.notes, "Cleared completion date.")
        with self.assertRaises(IntegrityError):
            ProjectChecklist.objects.create(project=self.project, checklist_item=item)

    def test_checklist_archive_state_is_project_specific(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        item = ChecklistItem.objects.create(name="Archived Standard")

        response = self.client.post(
            reverse("project_management"),
            {
                "action": "set_checklist_archived",
                "project_id": self.project.pk,
                "selected_project_id": self.project.pk,
                "checklist_item_id": item.pk,
                "archived": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        checklist = ProjectChecklist.objects.get(project=self.project, checklist_item=item)
        self.assertTrue(checklist.archived)
        response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )
        self.assertContains(
            response,
            'data-archived="true" hidden',
            html=False,
        )

        self.client.post(
            reverse("project_management"),
            {
                "action": "set_checklist_archived",
                "project_id": self.project.pk,
                "selected_project_id": self.project.pk,
                "checklist_item_id": item.pk,
            },
        )
        checklist.refresh_from_db()
        self.assertFalse(checklist.archived)

    def test_checklist_items_sort_by_update_due_date_with_nulls_first(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        undated_item = ChecklistItem.objects.create(
            name="Undated Standard",
            review_interval_days=1,
        )
        later_due_item = ChecklistItem.objects.create(
            name="Later Due Standard",
            review_interval_days=60,
        )
        sooner_due_item = ChecklistItem.objects.create(
            name="Sooner Due Standard",
            review_interval_days=1,
        )
        ProjectChecklist.objects.create(
            project=self.project,
            checklist_item=later_due_item,
            updated_at=date(2026, 1, 1),
        )
        sooner_due = ProjectChecklist.objects.create(
            project=self.project,
            checklist_item=sooner_due_item,
            updated_at=date(2026, 2, 1),
        )
        self.assertEqual(sooner_due.update_due, date(2026, 2, 2))

        response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )

        ordered_names = [
            checklist["item"].name
            for checklist in response.context["projects"][0].management_checklist
            if checklist["item"].pk
            in {undated_item.pk, later_due_item.pk, sooner_due_item.pk}
        ]
        self.assertEqual(
            ordered_names,
            [undated_item.name, sooner_due_item.name, later_due_item.name],
        )

    def test_checklist_validation_renders_bound_card_without_saving(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        item = ChecklistItem.objects.create(name="Validation Standard")

        response = self.client.post(
            reverse("project_management"),
            {
                "action": "save_checklist",
                "project_id": self.project.pk,
                "selected_project_id": self.project.pk,
                "checklist_item_id": item.pk,
                f"checklist-{item.pk}-notes": "Keep these notes visible.",
                f"checklist-{item.pk}-updated_at": "not-a-date",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid date.")
        self.assertContains(response, "Keep these notes visible.")
        self.assertFalse(
            ProjectChecklist.objects.filter(
                project=self.project,
                checklist_item=item,
            ).exists()
        )

    def test_zero_allocation_weights_and_action_lifecycle(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        self.project.allocation_weight = 0
        self.project.save(update_fields=["allocation_weight"])
        response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )
        displayed_project = response.context["projects"][0]
        self.assertEqual(displayed_project.time_totals["total"], 0)
        self.client.post(
            reverse("project_management"),
            {
                "action": "add_action_item",
                "project_id": self.project.pk,
                f"new-action-{self.project.pk}-description": "Write the README.",
            },
        )
        item = ProjectActionItem.objects.get(project=self.project)
        self.client.post(reverse("project_management"), {"action": "complete_action_item", "action_item_id": item.pk})
        item.refresh_from_db()
        self.assertIsNotNone(item.completed_at)
        self.client.post(reverse("project_management"), {"action": "reopen_action_item", "action_item_id": item.pk})
        item.refresh_from_db()
        self.assertIsNone(item.completed_at)

    def test_project_alpha_dropdown_uses_valid_full_history_totals(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        no_time_project = Project.objects.create(
            title="No Time",
            allocation_weight=2,
        )
        low_alpha_project = Project.objects.create(
            title="Low Alpha",
            allocation_weight=2,
        )
        high_alpha_project = Project.objects.create(
            title="High Alpha",
            allocation_weight=1,
        )
        no_weight_project = Project.objects.create(
            title="No Weight",
            allocation_weight=0,
        )
        inactive_project = Project.objects.create(
            title="Inactive Project",
            allocation_weight=1,
            is_active=False,
        )
        started_at = timezone.now() - timedelta(days=90)

        def create_entry(external_id: Any, project: Any, duration_seconds: Any, **flags: Any) -> None:
            """Executes this callable."""
            TogglTimeEntry.objects.create(
                external_id=external_id,
                project=project,
                started_at=started_at,
                duration_seconds=duration_seconds,
                **flags,
            )

        create_entry("low-alpha", low_alpha_project, 7200)
        create_entry("high-alpha", high_alpha_project, 7200)
        create_entry("no-weight", no_weight_project, 7200)
        create_entry("inactive", inactive_project, 3600)
        create_entry("running-alpha", low_alpha_project, 36000, is_running=True)
        create_entry("ambiguous-alpha", low_alpha_project, 36000, is_ambiguous=True)
        create_entry("deleted-alpha", low_alpha_project, 36000, is_deleted_at_source=True)

        self.assertEqual(no_time_project.alpha, 0)
        self.assertEqual(low_alpha_project.alpha, 1)
        self.assertEqual(high_alpha_project.alpha, 2)
        self.assertIsNone(no_weight_project.alpha)

        response = self.client.get(reverse("project_management"))
        dropdown_projects = response.context["search_projects"]
        dropdown_projects_by_id = {project.pk: project for project in dropdown_projects}
        self.assertNotIn(inactive_project.pk, dropdown_projects_by_id)
        self.assertEqual(
            [
                project.pk
                for project in dropdown_projects
                if project.pk
                in {
                    no_time_project.pk,
                    low_alpha_project.pk,
                    high_alpha_project.pk,
                    no_weight_project.pk,
                }
            ],
            [
                no_time_project.pk,
                low_alpha_project.pk,
                high_alpha_project.pk,
                no_weight_project.pk,
            ],
        )
        self.assertEqual(
            dropdown_projects_by_id[low_alpha_project.pk].management_selection_label,
            "Low Alpha (1.00)",
        )
        self.assertEqual(
            dropdown_projects_by_id[no_weight_project.pk].management_selection_label,
            "No Weight (N/A)",
        )
        self.assertContains(response, 'value="Low Alpha (1.00)"', html=False)
        self.assertContains(response, 'value="No Weight (N/A)"', html=False)

        inactive_response = self.client.get(reverse("project_management"), {"inactive": "1"})
        self.assertIn(
            inactive_project.pk,
            {project.pk for project in inactive_response.context["search_projects"]},
        )

    def test_unselected_project_dashboard_groups_valid_time_by_week(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        other_project = Project.objects.create(title="Optimization Lab")
        inactive_project = Project.objects.create(
            title="Archived Project",
            is_active=False,
        )
        now = timezone.localtime()
        current_week_start = (now - timedelta(days=now.weekday())).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )

        def create_entry(external_id: Any, project: Any, started_at: Any, duration_seconds: Any, **flags: Any) -> None:
            """Executes this callable."""
            TogglTimeEntry.objects.create(
                external_id=external_id,
                project=project,
                started_at=started_at,
                duration_seconds=duration_seconds,
                **flags,
            )

        create_entry(
            "dashboard-current",
            self.project,
            current_week_start + timedelta(hours=1),
            7200,
        )
        create_entry(
            "dashboard-previous",
            other_project,
            current_week_start - timedelta(weeks=2) + timedelta(hours=1),
            3600,
        )
        create_entry(
            "dashboard-running",
            self.project,
            current_week_start + timedelta(hours=2),
            36000,
            is_running=True,
        )
        create_entry(
            "dashboard-ambiguous",
            self.project,
            current_week_start + timedelta(hours=3),
            36000,
            is_ambiguous=True,
        )
        create_entry(
            "dashboard-deleted",
            self.project,
            current_week_start + timedelta(hours=4),
            36000,
            is_deleted_at_source=True,
        )
        create_entry(
            "dashboard-inactive",
            inactive_project,
            current_week_start + timedelta(hours=5),
            3600,
        )

        response = self.client.get(reverse("project_management"))
        self.assertContains(response, "Project Time Dashboard")
        self.assertEqual(len(response.context["dashboard_weeks"]), 4)
        self.assertNotIn(
            inactive_project.pk,
            {project.pk for project in response.context["dashboard_projects"]},
        )
        hours_by_week_and_project = {
            (week_index, entry["project"].pk): entry["hours"]
            for week_index, week in enumerate(response.context["dashboard_weeks"])
            for entry in week["projects"]
        }
        self.assertEqual(hours_by_week_and_project[(3, self.project.pk)], 2)
        self.assertEqual(hours_by_week_and_project[(1, other_project.pk)], 1)

        selected_response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )
        self.assertNotContains(selected_response, "Project Time Dashboard")
        self.assertEqual(selected_response.context["dashboard_weeks"], [])

        inactive_response = self.client.get(
            reverse("project_management"),
            {"inactive": "1"},
        )
        self.assertIn(
            inactive_project.pk,
            {project.pk for project in inactive_response.context["dashboard_projects"]},
        )

    def test_dashboard_checklist_item_formset_adds_edits_and_deletes_items(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        checklist_item = ChecklistItem.objects.create(
            name="Editable Standard",
            guidance="Original guidance",
            review_interval_days=7,
        )
        response = self.client.get(reverse("project_management"))
        self.assertContains(response, "Checklist Items")
        self.assertContains(response, "Save Checklist Items")
        self.assertContains(response, "Add Checklist Item")

        def formset_payload(items: Any, *, delete_ids: Any=()) -> Any:
            """Executes this callable."""
            payload = {
                "action": "save_checklist_items",
                "checklist-items-TOTAL_FORMS": str(len(items)),
                "checklist-items-INITIAL_FORMS": str(len(items)),
                "checklist-items-MIN_NUM_FORMS": "0",
                "checklist-items-MAX_NUM_FORMS": "1000",
            }
            for index, item in enumerate(items):
                prefix = f"checklist-items-{index}"
                payload.update(
                    {
                        f"{prefix}-id": str(item.pk),
                        f"{prefix}-name": (
                            "Updated Standard"
                            if item.pk == checklist_item.pk
                            else item.name
                        ),
                        f"{prefix}-guidance": (
                            "Updated guidance"
                            if item.pk == checklist_item.pk
                            else item.guidance
                        ),
                        f"{prefix}-review_interval_days": item.review_interval_days or "",
                    }
                )
                if item.pk in delete_ids:
                    payload[f"{prefix}-DELETE"] = "on"
            return payload

        create_response = self.client.post(
            reverse("project_management"),
            {
                "action": "add_checklist_item",
                "new-checklist-item-name": "New Standard",
                "new-checklist-item-guidance": "New guidance",
                "new-checklist-item-review_interval_days": "14",
            },
        )
        self.assertRedirects(create_response, reverse("project_management"))
        new_item = ChecklistItem.objects.get(name="New Standard")
        self.assertEqual(
            ProjectChecklist.objects.filter(checklist_item=new_item).count(),
            Project.objects.count(),
        )

        items = list(ChecklistItem.objects.order_by("id"))
        update_response = self.client.post(
            reverse("project_management"),
            formset_payload(items),
        )
        self.assertRedirects(update_response, reverse("project_management"))
        checklist_item.refresh_from_db()
        self.assertEqual(checklist_item.name, "Updated Standard")
        self.assertEqual(checklist_item.guidance, "Updated guidance")

        deletable_item = ChecklistItem.objects.create(name="Deletable Standard")
        items = list(ChecklistItem.objects.order_by("id"))
        delete_response = self.client.post(
            reverse("project_management"),
            formset_payload(items, delete_ids={deletable_item.pk}),
        )
        self.assertRedirects(delete_response, reverse("project_management"))
        self.assertFalse(ChecklistItem.objects.filter(pk=deletable_item.pk).exists())

    def test_toggl_totals_include_only_completed_entries_for_selected_project(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        other_project = Project.objects.create(title="Event Planning")
        now = timezone.localtime()
        week_start = (now - timedelta(days=now.weekday())).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        four_weeks_start = week_start - timedelta(weeks=3)
        TogglSyncStatus.objects.create(
            pk=1,
            coverage_start_date=(now - timedelta(days=90)).date(),
            coverage_end_date=now.date(),
        )

        def create_entry(external_id: Any, *, project: Any, started_at: Any, duration_seconds: Any, **flags: Any) -> Any:
            """Executes this callable."""
            return TogglTimeEntry.objects.create(
                external_id=external_id,
                project=project,
                started_at=started_at,
                duration_seconds=duration_seconds,
                **flags,
            )

        create_entry("selected-week", project=self.project, started_at=week_start + timedelta(hours=1), duration_seconds=3600, source_project_name="Project Development")
        create_entry("selected-four-week", project=self.project, started_at=four_weeks_start + timedelta(days=1), duration_seconds=7200, source_project_name="Project Communication")
        create_entry("selected-old", project=self.project, started_at=four_weeks_start - timedelta(days=1), duration_seconds=10800, source_project_name="Project Development")
        create_entry("other-project", project=other_project, started_at=week_start + timedelta(hours=2), duration_seconds=36000)
        create_entry("unmatched", project=None, started_at=week_start + timedelta(hours=2), duration_seconds=36000)
        create_entry("running", project=self.project, started_at=week_start + timedelta(hours=2), duration_seconds=36000, is_running=True)
        create_entry("ambiguous", project=self.project, started_at=week_start + timedelta(hours=2), duration_seconds=36000, is_ambiguous=True)
        create_entry("deleted", project=self.project, started_at=week_start + timedelta(hours=2), duration_seconds=36000, is_deleted_at_source=True)

        response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )

        displayed_project = response.context["projects"][0]
        self.assertEqual(displayed_project.time_totals, {"week": 1, "four_weeks": 3, "total": 6})
        self.assertContains(response, "This week:</strong> 1.0 hours", html=False)
        self.assertContains(response, "Last four weeks:</strong> 3.0 hours", html=False)
        self.assertContains(response, "Total:</strong> 6.0 hours", html=False)
        self.assertNotContains(response, "coverage:")
        self.assertEqual(
            displayed_project.toggl_project_totals,
            [
                {
                    "name": "Project Communication",
                    "duration": "2 hours",
                    "seconds": 7200,
                },
                {
                    "name": "Project Development",
                    "duration": "4 hours",
                    "seconds": 14400,
                },
            ],
        )
        self.assertContains(response, "Time by Toggl Project")
        self.assertContains(response, "Project Development")
        self.assertContains(response, "Project Communication")
        self.assertNotContains(response, "No Toggl project")

    def test_toggl_breakdown_maps_missing_activity_names_and_shows_minutes(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)
        start = timezone.now() - timedelta(days=1)
        end = timezone.now()
        import_time_entries(
            [
                {
                    "id": 301,
                    "start": start.isoformat(),
                    "stop": (start + timedelta(minutes=4)).isoformat(),
                    "duration": 240,
                    "project_id": 55,
                    "tags": ["Career App"],
                }
            ],
            start=start,
            end=end,
            source_project_names={"55": "Project Communication"},
        )

        response = self.client.get(
            reverse("project_management"),
            {"project_id": self.project.pk},
        )

        entry = TogglTimeEntry.objects.get(external_id="301")
        self.assertEqual(entry.source_project_name, "Project Communication")
        self.assertEqual(
            response.context["projects"][0].toggl_project_totals,
            [
                {
                    "name": "Project Communication",
                    "duration": "4 minutes",
                    "seconds": 240,
                }
            ],
        )
        self.assertContains(response, "Project Communication")
        self.assertContains(response, "4 minutes")

    @override_settings(TOGGL_API_TOKEN="test-token", TOGGL_IMPORT_DAYS=7)
    @patch("app.services.toggl.fetch_time_entries", return_value=[])
    @patch("app.services.toggl.fetch_toggl_projects")
    def test_toggl_sync_backfills_and_refreshes_activity_names(
        self,
        fetch_toggl_projects_mock: Any,
        fetch_time_entries_mock: Any,
    ) -> None:
        """Verifies the expected behavior."""
        blank_name_entry = TogglTimeEntry.objects.create(
            external_id="blank-activity-name",
            project=self.project,
            source_project_id="220639472",
            source_project_name="",
            started_at=timezone.now() - timedelta(days=1),
            duration_seconds=240,
        )
        stale_name_entry = TogglTimeEntry.objects.create(
            external_id="stale-activity-name",
            project=self.project,
            source_project_id="220639472",
            source_project_name="Old Project Communication",
            started_at=timezone.now() - timedelta(days=1),
            duration_seconds=240,
        )
        fetch_toggl_projects_mock.side_effect = [
            {"220639472": "Project Communication"},
            {"220639472": "Renamed Project Communication"},
        ]

        sync_toggl_time_entries()
        blank_name_entry.refresh_from_db()
        stale_name_entry.refresh_from_db()
        self.assertEqual(blank_name_entry.source_project_name, "Project Communication")
        self.assertEqual(stale_name_entry.source_project_name, "Project Communication")

        sync_toggl_time_entries()
        blank_name_entry.refresh_from_db()
        self.assertEqual(
            blank_name_entry.source_project_name,
            "Renamed Project Communication",
        )
        self.assertEqual(fetch_toggl_projects_mock.call_count, 2)
        self.assertEqual(fetch_time_entries_mock.call_count, 2)

    def test_toggl_import_does_not_replace_a_known_name_with_blank(self) -> None:
        """Verifies the expected behavior."""
        start = timezone.now() - timedelta(days=1)
        end = timezone.now()
        entry = TogglTimeEntry.objects.create(
            external_id="preserve-known-activity-name",
            project=self.project,
            source_project_id="220639472",
            source_project_name="Project Communication",
            started_at=start,
            duration_seconds=240,
        )

        import_time_entries(
            [
                {
                    "id": entry.external_id,
                    "start": start.isoformat(),
                    "stop": (start + timedelta(minutes=4)).isoformat(),
                    "duration": 240,
                    "project_id": 220639472,
                    "tags": ["Career App"],
                }
            ],
            start=start,
            end=end,
            source_project_names={},
        )

        entry.refresh_from_db()
        self.assertEqual(entry.source_project_name, "Project Communication")

    def test_toggl_import_is_idempotent_and_flags_multiple_tag_matches(self) -> None:
        """Verifies the expected behavior."""
        other_project = Project.objects.create(title="Event Planning", toggl_tag_name="Event Planning App")
        start = timezone.now() - timedelta(days=2)
        end = timezone.now()
        entries = [
            {
                "id": 101,
                "start": start.isoformat(),
                "stop": (start + timedelta(hours=1)).isoformat(),
                "duration": 3600,
                "project_id": 9,
                "project_name": "Software Projects",
                "description": "Implemented sync.",
                "tags": ["Career App"],
            },
            {
                "id": 102,
                "start": start.isoformat(),
                "stop": (start + timedelta(hours=1)).isoformat(),
                "duration": 3600,
                "tags": ["Career App", "Event Planning App"],
            },
        ]
        first = import_time_entries(entries, start=start, end=end)
        second = import_time_entries(entries, start=start, end=end)
        self.assertEqual(first.created, 2)
        self.assertEqual(second.created, 0)
        self.assertEqual(TogglTimeEntry.objects.count(), 2)
        self.assertEqual(TogglTimeEntry.objects.get(external_id="101").project, self.project)
        ambiguous = TogglTimeEntry.objects.get(external_id="102")
        self.assertTrue(ambiguous.is_ambiguous)
        self.assertIsNone(ambiguous.project)
        self.assertEqual(other_project.toggl_time_entries.count(), 0)

    def test_toggl_reconciliation_only_marks_entries_inside_exact_window(self) -> None:
        """Verifies the expected behavior."""
        end = timezone.now()
        start = end - timedelta(days=30)
        inside_entry = TogglTimeEntry.objects.create(
            external_id="inside-window",
            project=self.project,
            started_at=start + timedelta(seconds=1),
            duration_seconds=60,
        )
        outside_entry = TogglTimeEntry.objects.create(
            external_id="outside-window",
            project=self.project,
            started_at=start - timedelta(seconds=1),
            duration_seconds=60,
        )

        import_time_entries([], start=start, end=end)

        inside_entry.refresh_from_db()
        outside_entry.refresh_from_db()
        self.assertTrue(inside_entry.is_deleted_at_source)
        self.assertFalse(outside_entry.is_deleted_at_source)

    @override_settings(TOGGL_MAX_IMPORT_DAYS=30)
    def test_toggl_import_days_are_positive_and_limited(self) -> None:
        """Verifies the expected behavior."""
        self.assertEqual(validate_import_days(30), 30)
        with self.assertRaisesMessage(
            TogglSyncError,
            "Days back must be a positive whole number.",
        ):
            validate_import_days(0)
        with self.assertRaisesMessage(
            TogglSyncError,
            "Toggl supports importing at most 30 days at a time.",
        ):
            validate_import_days(31)


class EducationDisplayModeTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        user_model = get_user_model()
        self.administrator = user_model.objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="education-visitor",
            password="test-password",
        )
        country = Country.objects.create(name="United States", code="USA")
        state = State.objects.create(name="Colorado", abbreviation="CO", country=country)
        city = City.objects.create(name="Denver", state=state)
        self.school = School.objects.create(name="Example University", city=city)
        self.education = Education.objects.create(
            school=self.school,
            degree="Master of Science",
            field_of_study="Data Science",
            start_date=date(2023, 8, 1),
            end_date=date(2025, 5, 1),
            gpa="3.90",
            description="Advanced data science study.",
        )
        self.course = Course.objects.create(
            education=self.education,
            title="Data Engineering",
            code="DS 600",
            description="Data pipeline course.",
            grade="A",
        )
        self.skill = Skill.objects.create(name="Python", type="Language")
        self.other_skill = Skill.objects.create(name="SQL", type="Language")
        self.course.skills.add(self.skill)

    def test_administrator_defaults_to_tools_and_can_switch_modes(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        tools_response = self.client.get(reverse("courses"))
        presentation_response = self.client.get(
            reverse("courses"),
            {"mode": "presentation"},
        )
        editing_response = self.client.get(
            reverse("courses"),
            {"mode": "editing"},
        )

        self.assertEqual(tools_response.context["education_mode"], "application_tools")
        self.assertContains(tools_response, "Copy All")
        self.assertEqual(presentation_response.context["education_mode"], "presentation")
        self.assertNotContains(presentation_response, "Copy All")
        self.assertContains(presentation_response, "Relevant Courses")
        self.assertContains(presentation_response, "Show Description")
        self.assertContains(
            presentation_response,
            'id="course-presentation-description-',
            html=False,
        )
        self.assertContains(
            presentation_response,
            "course-presentation-description-button",
        )
        self.assertEqual(editing_response.context["education_mode"], "editing")
        self.assertContains(editing_response, "Save Education")
        self.assertContains(editing_response, "Save Course")
        self.assertContains(editing_response, "Skills in Course")
        self.assertContains(editing_response, 'draggable="true"', html=False)

    def test_public_users_are_forced_to_presentation_mode(self) -> None:
        """Verifies the expected behavior."""
        anonymous_response = self.client.get(
            reverse("courses"),
            {"mode": "editing"},
        )
        self.client.force_login(self.other_user)
        signed_in_response = self.client.get(
            reverse("courses"),
            {"mode": "application_tools"},
        )

        for response in (anonymous_response, signed_in_response):
            self.assertEqual(response.context["education_mode"], "presentation")
            self.assertContains(response, "Example University")
            self.assertNotContains(response, "Application Tools")
            self.assertNotContains(response, "Save Education")

    def test_owner_can_save_education_and_course_sections(self) -> None:
        """Verifies the expected behavior."""
        self.client.force_login(self.administrator)

        education_response = self.client.post(
            reverse("save_education", args=[self.education.pk]),
            {
                f"education-{self.education.pk}-school": self.school.pk,
                f"education-{self.education.pk}-degree": "Master of Science",
                f"education-{self.education.pk}-field_of_study": "Analytics",
                f"education-{self.education.pk}-start_date": "2023-08-01",
                f"education-{self.education.pk}-end_date": "2025-05-01",
                f"education-{self.education.pk}-graduated": "on",
                f"education-{self.education.pk}-gpa": "3.95",
                f"education-{self.education.pk}-honors": "Honors",
                f"education-{self.education.pk}-description": "Updated education description.",
            },
        )
        course_response = self.client.post(
            reverse("save_course_section", args=[self.course.pk, "details"]),
            {
                f"course-{self.course.pk}-details-title": "Updated Course",
                f"course-{self.course.pk}-details-code": "DS 610",
                f"course-{self.course.pk}-details-description": "Updated course description.",
                f"course-{self.course.pk}-details-grade": "A",
                f"course-{self.course.pk}-details-resume_ready": "on",
            },
        )
        skills_response = self.client.post(
            reverse("save_course_section", args=[self.course.pk, "skills"]),
            {f"course-{self.course.pk}-skills-skills": [self.other_skill.pk]},
        )

        self.assertJSONEqual(education_response.content, {"message": "Education saved."})
        self.assertJSONEqual(course_response.content, {"message": "Course saved."})
        self.assertJSONEqual(skills_response.content, {"message": "Course saved."})
        self.education.refresh_from_db()
        self.course.refresh_from_db()
        self.assertEqual(self.education.field_of_study, "Analytics")
        self.assertEqual(self.course.title, "Updated Course")
        self.assertTrue(self.course.resume_ready)
        self.assertEqual(list(self.course.skills.all()), [self.other_skill])


class FreelancerSearchViewTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        cache.clear()
        self.search_url = reverse("freelancer_search")
        self.save_url = reverse("save_freelancer_project")

    def test_freelancer_search_uses_renamed_path(self) -> None:
        """Verifies the expected behavior."""
        self.assertEqual(self.search_url, "/freelancer_search")

    @patch("app.views.search_projects")
    def test_single_api_call_then_local_pagination_uses_cache(self, mock_search_projects: Any) -> None:
        """Verifies the expected behavior."""
        mock_search_projects.return_value = {
            "projects": [make_project(project_id) for project_id in range(1, 16)]
        }

        response = self.client.get(self.search_url, {"query": "  Python   Developer  "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_search_projects.call_count, 1)
        self.assertFalse(response.context["results_from_cache"])
        self.assertEqual(len(response.context["projects"]), 10)

        _, kwargs = mock_search_projects.call_args
        self.assertEqual(kwargs["offset"], 0)
        self.assertEqual(kwargs["limit"], SEARCH_API_RESULT_LIMIT)
        self.assertIn("submitdate_datetime", response.context["projects"][0])

        cached_response = self.client.get(
            self.search_url,
            {"query": "python developer", "page": 2},
        )

        self.assertEqual(cached_response.status_code, 200)
        self.assertEqual(mock_search_projects.call_count, 1)
        self.assertTrue(cached_response.context["results_from_cache"])
        self.assertEqual(cached_response.context["page_obj"].number, 2)
        self.assertEqual(len(cached_response.context["projects"]), 5)

    @patch("app.views.search_projects")
    def test_refresh_replaces_cached_results_with_one_api_call(self, mock_search_projects: Any) -> None:
        """Verifies the expected behavior."""
        mock_search_projects.side_effect = [
            {"projects": [make_project(1)]},
            {"projects": [make_project(2)]},
        ]

        first_response = self.client.get(self.search_url, {"query": "python"})
        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(mock_search_projects.call_count, 1)
        self.assertEqual(first_response.context["projects"][0]["id"], 1)

        refresh_response = self.client.get(
            self.search_url,
            {"query": "python", "refresh": 1},
        )

        self.assertEqual(refresh_response.status_code, 200)
        self.assertEqual(mock_search_projects.call_count, 2)
        self.assertFalse(refresh_response.context["results_from_cache"])
        self.assertEqual(refresh_response.context["projects"][0]["id"], 2)

        cached_response = self.client.get(self.search_url, {"query": "python"})
        self.assertEqual(cached_response.status_code, 200)
        self.assertEqual(mock_search_projects.call_count, 2)
        self.assertTrue(cached_response.context["results_from_cache"])
        self.assertEqual(cached_response.context["projects"][0]["id"], 2)

    @patch("app.views.search_projects")
    def test_rate_limited_projects_not_found_shows_friendly_message_and_is_not_cached(
        self,
        mock_search_projects: Any,
    ) -> None:
        """Verifies the expected behavior."""
        mock_search_projects.side_effect = ProjectsNotFoundException(
            "You have made too many of these requests",
            "429",
            "req-1",
        )

        response = self.client.get(self.search_url, {"query": "python"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, FREELANCER_RATE_LIMIT_MESSAGE)
        self.assertEqual(response.context["projects"], [])
        self.assertFalse(response.context["results_from_cache"])

        normalized_query = _normalize_search_query("python")
        cache_key = _build_search_cache_key(normalized_query)
        self.assertIsNone(cache.get(cache_key))

    def test_save_view_creates_project_and_skills_from_cached_results(self) -> None:
        """Verifies the expected behavior."""
        normalized_query = _normalize_search_query("Python Search")
        cache.set(
            _build_search_cache_key(normalized_query),
            [
                make_project(
                    101,
                    jobs=[
                        {"id": 11, "name": "Python", "category": {"id": 2, "name": "Languages"}},
                        {"id": 12, "name": "Django", "category": {"id": 3, "name": "Frameworks"}},
                    ],
                    upgrades={
                        "urgent": True,
                        "featured": True,
                        "nonpublic": True,
                        "enterprise": False,
                        "premium": True,
                        "sealed": False,
                        "NDA": True,
                    },
                )
            ],
            3600,
        )

        response = self.client.post(
            self.save_url,
            {"project_id": "101", "query": "Python Search", "page": "2"},
        )

        self.assertRedirects(response, f"{self.search_url}?query=Python+Search&page=2")

        saved_project = FreelancerProject.objects.get(freelancer_id=101)
        self.assertEqual(saved_project.title, "Project 101")
        self.assertEqual(saved_project.project_type, "fixed")
        self.assertEqual(saved_project.bid_count, 3)
        self.assertEqual(str(saved_project.bid_avg), "15.00")
        self.assertEqual(str(saved_project.budget_min), "10.00")
        self.assertEqual(str(saved_project.budget_max), "20.00")
        self.assertTrue(saved_project.urgent)
        self.assertTrue(saved_project.featured)
        self.assertTrue(saved_project.nonpublic)
        self.assertTrue(saved_project.premium)
        self.assertTrue(saved_project.nda_required)
        self.assertIsNotNone(saved_project.submitted_at)
        self.assertIsNotNone(saved_project.free_bids_expire_at)
        self.assertEqual(saved_project.raw_json["id"], 101)

        saved_skill_ids = set(
            saved_project.freelancer_skills.values_list("id", flat=True)
        )
        self.assertEqual(saved_skill_ids, {11, 12})
        self.assertTrue(FreelancerSkill.objects.filter(id=11, name="Python").exists())
        self.assertTrue(FreelancerSkill.objects.filter(id=12, name="Django").exists())

        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(str(messages[0]), 'Saved "Project 101".')

    def test_save_view_updates_existing_project_and_synchronizes_skills(self) -> None:
        """Verifies the expected behavior."""
        old_skill = FreelancerSkill.objects.create(id=21, name="Old Skill")
        project = FreelancerProject.objects.create(
            freelancer_id=202,
            title="Old Title",
            description="Old Description",
            status="pending",
            deleted=False,
            project_type="hourly",
        )
        project.freelancer_skills.set([old_skill])

        normalized_query = _normalize_search_query("python")
        cache.set(
            _build_search_cache_key(normalized_query),
            [
                make_project(
                    202,
                    title="Updated Title",
                    jobs=[
                        {"id": 22, "name": "New Skill", "category": {"id": 4, "name": "Tools"}},
                    ],
                )
            ],
            3600,
        )

        response = self.client.post(
            self.save_url,
            {"project_id": "202", "query": "python", "page": "1"},
        )

        self.assertRedirects(response, f"{self.search_url}?query=python&page=1")

        project.refresh_from_db()
        self.assertEqual(project.title, "Updated Title")
        self.assertEqual(
            list(project.freelancer_skills.values_list("id", flat=True)),
            [22],
        )

    def test_save_view_shows_friendly_error_when_project_missing_from_cache(self) -> None:
        """Verifies the expected behavior."""
        normalized_query = _normalize_search_query("python")
        cache.set(
            _build_search_cache_key(normalized_query),
            [make_project(301)],
            3600,
        )

        response = self.client.post(
            self.save_url,
            {"project_id": "999", "query": "python", "page": "3"},
        )

        self.assertRedirects(response, f"{self.search_url}?query=python&page=3")
        self.assertFalse(FreelancerProject.objects.exists())

        messages = list(get_messages(response.wsgi_request))
        self.assertEqual(
            str(messages[0]),
            "That Freelancer project is no longer available in the cached search results. Please search again.",
        )

    def test_search_results_show_saved_indicator_for_existing_projects(self) -> None:
        """Verifies the expected behavior."""
        FreelancerProject.objects.create(
            freelancer_id=401,
            title="Saved Project",
            description="Saved description",
            status="active",
            deleted=False,
            project_type="fixed",
        )

        normalized_query = _normalize_search_query("python")
        cache.set(
            _build_search_cache_key(normalized_query),
            [make_project(401), make_project(402)],
            3600,
        )

        response = self.client.get(self.search_url, {"query": "python"})

        self.assertEqual(response.status_code, 200)
        projects_by_id = {project["id"]: project for project in response.context["projects"]}
        self.assertTrue(projects_by_id[401]["is_saved"])
        self.assertFalse(projects_by_id[402]["is_saved"])
        self.assertContains(response, "Saved")
        self.assertContains(response, 'name="project_id" value="402"', html=False)


class CandidateBackgroundServiceTests(TestCase):
    def test_builds_detailed_background_from_public_resume_data(self) -> None:
        """Verifies the expected behavior."""
        school = School.objects.create(name="State University")
        education = Education.objects.create(
            school=school,
            degree="Master of Science",
            field_of_study="Data Science",
            start_date="2023-08-01",
            end_date="2025-05-01",
            description="Advanced analytics and machine learning.",
        )
        python = Skill.objects.create(name="Python", type="Language", rating=5)
        sql = Skill.objects.create(name="SQL", type="Technology", rating=4)
        course = Course.objects.create(
            education=education,
            code="DS 610",
            title="Advanced Analytics",
            description="Applied predictive modeling.",
            resume_ready=False,
        )
        course.skills.set([python])

        company = Company.objects.create(name="Example Co")
        role = Role.objects.create(
            company=company,
            title="Data Analyst",
            start_date="2024-01-01",
            end_date="2025-01-01",
            description="Built institutional reporting.",
            is_public=True,
        )
        role.skills.set([python, sql])
        RoleTask.objects.create(
            role=role,
            description="Built automated SQL reports.",
            resume_ready=False,
        )
        private_role = Role.objects.create(
            company=company,
            title="Private Role",
            start_date="2025-01-01",
            is_public=False,
        )
        RoleTask.objects.create(role=private_role, description="Do not include this.")

        project = Project.objects.create(
            title="Career Portal",
            short_description="Job search application.",
            description="Django application for managing a job search.",
            start_date="2025-01-01",
            resume_ready=False,
            is_public=True,
        )
        project.skills.set([python, sql])
        ProjectTask.objects.create(
            project=project,
            description="Implemented job-search workflows.",
            resume_ready=False,
        )
        Project.objects.create(title="Private Project", is_public=False)

        with self.assertNumQueries(10):
            background = build_candidate_background()

        self.assertIn("Candidate Background", background)
        self.assertIn("EDUCATION", background)
        self.assertIn("Master of Science, Data Science — State University", background)
        self.assertIn("DS 610: Advanced Analytics", background)
        self.assertIn("Applied predictive modeling.", background)
        self.assertIn("PROFESSIONAL EXPERIENCE", background)
        self.assertIn("Data Analyst — Example Co", background)
        self.assertIn("Built automated SQL reports.", background)
        self.assertIn("PROJECTS", background)
        self.assertIn("Career Portal", background)
        self.assertIn("Implemented job-search workflows.", background)
        self.assertIn("TECHNICAL SKILLS", background)
        self.assertIn("Python (Language; rating 5/5)", background)
        self.assertNotIn("Private Role", background)
        self.assertNotIn("Private Project", background)


class JobEvaluationServiceTests(TestCase):
    @override_settings(
        OPENAI_API_KEY="test-api-key",
        OPENAI_JOB_EVALUATION_MODEL="test-model",
    )
    @patch(
        "app.services.job_evaluation.build_candidate_background",
        return_value="Candidate Background\n- Python",
    )
    @patch("app.services.job_evaluation.OpenAI")
    def test_evaluates_posting_with_structured_output(
        self,
        mock_openai: Any,
        mock_build_background: Any,
    ) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
            url="https://jobs.example.com/1",
            description="Build Python data pipelines.",
        )
        response = SimpleNamespace(
            output_parsed=JobEvaluation(
                apply=True,
                explanation="Python experience matches the role.",
            ),
            output=[],
            status="completed",
        )
        mock_openai.return_value.responses.parse.return_value = response

        evaluation = evaluate_job_posting(job_posting)

        self.assertTrue(evaluation.apply)
        self.assertEqual(evaluation.explanation, "Python experience matches the role.")
        mock_build_background.assert_called_once_with()
        parse_kwargs = mock_openai.return_value.responses.parse.call_args.kwargs
        self.assertEqual(parse_kwargs["model"], "test-model")
        self.assertIs(parse_kwargs["text_format"], JobEvaluation)
        self.assertIn("Data Engineer", parse_kwargs["input"][1]["content"])
        self.assertIn("Candidate Background", parse_kwargs["input"][1]["content"])
        instructions = " ".join(parse_kwargs["input"][0]["content"].split())
        self.assertIn(
            "willing to relocate anywhere in the United States", instructions
        )
        self.assertIn("remote, hybrid, and fully on-site work", instructions)
        self.assertIn("Missing preferred technologies", instructions)
        self.assertIn("substantial, consequential mismatches", instructions)
        self.assertIn("absent qualification in the supplied background", instructions)
        self.assertIn("only when the posting explicitly makes the requirement material", instructions)
        job_posting.refresh_from_db()
        self.assertIsNone(job_posting.apply_to)

    @override_settings(
        OPENAI_API_KEY="test-api-key",
        OPENAI_JOB_EVALUATION_MODEL="test-model",
    )
    @patch("app.services.job_evaluation.build_candidate_background", return_value="Background")
    @patch("app.services.job_evaluation.OpenAI")
    def test_evaluation_request_includes_assumptions_and_genuine_barriers(
        self,
        mock_openai: Any,
        mock_build_background: Any,
    ) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Senior Backend Engineer",
            company_name="Example Co",
            description=(
                "Hybrid in New York City. Long hours may be required. "
                "Preferred: Rust. Required: active security clearance."
            ),
        )
        mock_openai.return_value.responses.parse.return_value = SimpleNamespace(
            output_parsed=JobEvaluation(apply=False, explanation="Mocked result."),
            output=[],
            status="completed",
        )

        evaluate_job_posting(job_posting)

        instructions = " ".join(
            mock_openai.return_value.responses.parse.call_args.kwargs["input"][0]["content"].split()
        )
        self.assertIn(
            "unconfirmed willingness to relocate or work on-site as a negative factor",
            instructions,
        )
        self.assertIn("long hours, extensive travel", instructions)
        self.assertIn("consideration, not as evidence", instructions)
        self.assertIn(
            "Do not automatically reject a role solely because it requests more experience",
            instructions,
        )
        self.assertIn("security clearances", instructions)
        self.assertIn("only when the posting explicitly makes the requirement material", instructions)
        self.assertIn(
            "do not assume the candidate meets or fails it",
            instructions,
        )
        mock_build_background.assert_called_once_with()

    @override_settings(
        OPENAI_API_KEY="test-api-key",
        OPENAI_JOB_EVALUATION_MODEL="test-model",
    )
    @patch("app.services.job_evaluation.build_candidate_background", return_value="Background")
    @patch("app.services.job_evaluation.OpenAI")
    def test_evaluation_request_distinguishes_unknowns_from_gaps(
        self,
        mock_openai: Any,
        mock_build_background: Any,
    ) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Backend Engineer",
            company_name="Example Co",
            description="Build Django APIs. Preferred: Kubernetes.",
        )
        mock_openai.return_value.responses.parse.return_value = SimpleNamespace(
            output_parsed=JobEvaluation(apply=True, explanation="Mocked result."),
            output=[],
            status="completed",
        )

        evaluate_job_posting(job_posting)

        parse_kwargs = mock_openai.return_value.responses.parse.call_args.kwargs
        self.assertIs(parse_kwargs["text_format"], JobEvaluation)
        instructions = " ".join(parse_kwargs["input"][0]["content"].split())
        self.assertIn(
            "unverified, not a confirmed deficiency",
            instructions,
        )
        self.assertIn("not demonstrated in the supplied background", instructions)
        self.assertIn("Do not describe undocumented experience as", instructions)
        self.assertIn("Django application", instructions)
        self.assertIn("deployed on Render", instructions)
        self.assertIn("Mention unknowns only when an explicit, material job requirement", instructions)
        self.assertIn("Avoid speculative concerns, generic disclaimers", instructions)
        mock_build_background.assert_called_once_with()

    @override_settings(
        OPENAI_API_KEY="test-api-key",
        OPENAI_JOB_EVALUATION_MODEL="test-model",
    )
    @patch("app.services.job_evaluation.build_candidate_background", return_value="Background")
    @patch("app.services.job_evaluation.OpenAI")
    def test_evaluation_request_distinguishes_requirements_from_responsibilities(
        self,
        mock_openai: Any,
        mock_build_background: Any,
    ) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Founding Engineer",
            company_name="Example Co",
            description=(
                "Architect and scale our platform. Required: five years of "
                "distributed-systems design experience."
            ),
        )
        mock_openai.return_value.responses.parse.return_value = SimpleNamespace(
            output_parsed=JobEvaluation(apply=False, explanation="Mocked result."),
            output=[],
            status="completed",
        )

        evaluate_job_posting(job_posting)

        parse_kwargs = mock_openai.return_value.responses.parse.call_args.kwargs
        self.assertIs(parse_kwargs["text_format"], JobEvaluation)
        self.assertIn("Founding Engineer", parse_kwargs["input"][1]["content"])
        self.assertIn(
            "five years of distributed-systems design experience",
            parse_kwargs["input"][1]["content"],
        )
        instructions = " ".join(parse_kwargs["input"][0]["content"].split())
        self.assertIn(
            "Separate explicit hiring requirements, stated job responsibilities",
            instructions,
        )
        self.assertIn(
            "do not automatically require prior professional performance of that exact task",
            instructions,
        )
        self.assertIn(
            "Do not convert responsibilities into mandatory prior experience",
            instructions,
        )
        self.assertIn(
            "not explicit requirements",
            instructions,
        )
        self.assertIn(
            "founding-engineer title alone does not establish a minimum number of years",
            instructions,
        )
        self.assertIn(
            "does not by itself require prior large-scale distributed-systems experience",
            instructions,
        )
        self.assertIn(
            "substantially beyond a plausible transition from the demonstrated background",
            instructions,
        )
        self.assertIn(
            "competitiveness concern from a confirmed failure to meet a stated requirement",
            instructions,
        )
        mock_build_background.assert_called_once_with()

    @override_settings(OPENAI_API_KEY="test-api-key")
    @patch("app.services.job_evaluation.build_candidate_background", return_value="Background")
    @patch("app.services.job_evaluation.OpenAI")
    def test_rejects_refused_or_unparsed_evaluation(self, mock_openai: Any, mock_background: Any) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
        )
        mock_openai.return_value.responses.parse.return_value = SimpleNamespace(
            output_parsed=None,
            output=[SimpleNamespace(content=[SimpleNamespace(refusal="Cannot comply")])],
            status="completed",
        )

        with self.assertRaisesMessage(JobEvaluationRefusalError, "Cannot comply"):
            evaluate_job_posting(job_posting)

        mock_openai.return_value.responses.parse.return_value = SimpleNamespace(
            output_parsed=None,
            output=[],
            status="completed",
        )
        with self.assertRaises(JobEvaluationParseError):
            evaluate_job_posting(job_posting)

    @patch("app.management.commands.evaluate_job.evaluate_job_posting")
    def test_evaluate_job_command_prints_evaluation_without_saving(self, mock_evaluate: Any) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
        )
        mock_evaluate.return_value = JobEvaluation(
            apply=False,
            explanation="The role requires more senior experience.",
        )
        output = StringIO()

        call_command("evaluate_job", job_posting.pk, stdout=output)

        self.assertIn("Job Posting: Data Engineer — Example Co", output.getvalue())
        self.assertIn("Apply: No", output.getvalue())
        self.assertIn("more senior experience", output.getvalue())
        job_posting.refresh_from_db()
        self.assertIsNone(job_posting.apply_to)

    def test_evaluate_job_command_rejects_unknown_posting_id(self) -> None:
        """Verifies the expected behavior."""
        with self.assertRaisesMessage(CommandError, "Job posting with ID 999 does not exist"):
            call_command("evaluate_job", 999)


class CoverLetterServiceTests(TestCase):
    @override_settings(
        OPENAI_API_KEY="test-api-key",
        OPENAI_JOB_EVALUATION_MODEL="test-model",
    )
    @patch(
        "app.services.cover_letter.build_candidate_background",
        return_value="Candidate Background\n- Python",
    )
    @patch("app.services.cover_letter.OpenAI")
    def test_generates_cover_letter_from_application_context(
        self,
        mock_openai: Any,
        mock_build_background: Any,
    ) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
                url="https://jobs.example.com/1",
                description="Build Python data pipelines.",
            )
        )
        mock_openai.return_value.responses.create.return_value = SimpleNamespace(
            output_text="Dear Hiring Manager,\n\nI am interested in this role.",
            output=[],
            status="completed",
        )

        cover_letter = generate_cover_letter(application)

        self.assertEqual(
            cover_letter,
            "Dear Hiring Manager,\n\nI am interested in this role.",
        )
        mock_build_background.assert_called_once_with()
        create_kwargs = mock_openai.return_value.responses.create.call_args.kwargs
        self.assertEqual(create_kwargs["model"], "test-model")
        self.assertIn("Do not include a closing", create_kwargs["input"][0]["content"])
        self.assertIn("signature", create_kwargs["input"][0]["content"])
        self.assertIn("Data Engineer", create_kwargs["input"][1]["content"])
        self.assertIn("Candidate Background", create_kwargs["input"][1]["content"])
        application.refresh_from_db()
        self.assertEqual(application.cover_letter, "")

    @override_settings(OPENAI_API_KEY="test-api-key")
    @patch("app.services.cover_letter.build_candidate_background", return_value="Background")
    @patch("app.services.cover_letter.OpenAI")
    def test_rejects_refused_or_empty_cover_letters(self, mock_openai: Any, mock_background: Any) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            )
        )
        mock_openai.return_value.responses.create.return_value = SimpleNamespace(
            output_text="",
            output=[SimpleNamespace(content=[SimpleNamespace(refusal="Cannot comply")])],
            status="completed",
        )

        with self.assertRaisesMessage(CoverLetterRefusalError, "Cannot comply"):
            generate_cover_letter(application)

        mock_openai.return_value.responses.create.return_value = SimpleNamespace(
            output_text="",
            output=[],
            status="completed",
        )
        with self.assertRaises(CoverLetterParseError):
            generate_cover_letter(application)

    @patch(
        "app.services.cover_letter_pdf.timezone.localdate",
        return_value=date(2026, 10, 7),
    )
    def test_builds_pdf_with_a_sanitized_filename(self, mock_localdate: Any) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co.",
            ),
            cover_letter="Dear Hiring Manager,\n\nI build Python data systems.",
        )

        pdf_content = build_cover_letter_pdf(application)

        self.assertTrue(pdf_content.startswith(b"%PDF"))
        self.assertEqual(
            cover_letter_filename(application),
            "26.10.07 Data Engineer @ Example Co Cover Letter.pdf",
        )


class ApplicationReferencePageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.country = Country.objects.create(name="United States", code="USA")
        self.state = State.objects.create(
            name="Montana",
            abbreviation="MT",
            country=self.country,
        )
        self.city = City.objects.create(name="Helena", state=self.state)
        self.address = Address.objects.create(
            street_1="1 Main St",
            street_2="Suite 200",
            city=self.city,
            postal_code="59601",
        )
        self.company = Company.objects.create(
            name="Carroll College",
            address=self.address,
            website="https://www.carroll.edu",
            phone="406-447-4300",
        )
        self.school = School.objects.create(name="State University", city=self.city)
        self.education = Education.objects.create(
            school=self.school,
            degree="Master of Science",
            field_of_study="Data Science",
            start_date="2023-08-15",
            end_date="2025-05-20",
            gpa="3.95",
            honors="Graduate Honors",
            description="Focused on advanced analytics and machine learning.",
        )
        self.python_skill = Skill.objects.create(name="Python", type="Language")
        self.sql_skill = Skill.objects.create(name="SQL", type="Technology")
        self.research_skill = Skill.objects.create(name="Research", type="Domain")

    def test_experience_page_uses_complete_role_data_and_hides_supervisors(self) -> None:
        """Verifies the expected behavior."""
        earlier_role = Role.objects.create(
            company=self.company,
            title="Analyst",
            start_date="2022-01-01",
            end_date="2023-01-01",
            description="Earlier role description.",
        )
        role = Role.objects.create(
            company=self.company,
            title="Assistant Director of Institutional Research",
            start_date="2024-08-01",
            end_date="2026-03-01",
            description="Led reporting and analytics projects.",
            reason_for_leaving="Position ended.",
            starting_pay="0.00",
            ending_pay="72000.00",
            pay_frequency=Role.PayFrequency.MONTHLY,
        )
        role.skills.set([self.sql_skill, self.python_skill])
        RoleTask.objects.create(role=role, description="Second task", sort_order=2)
        RoleTask.objects.create(role=role, description="First task", sort_order=1)
        Supervisor.objects.create(
            role=role,
            name="Supervisor Name",
            title="Director",
            email="boss@example.com",
            phone="555-123-4567",
        )

        response = self.client.get(reverse("experience"))

        self.assertEqual(response.status_code, 200)
        roles = list(response.context["roles"])
        self.assertEqual([item.pk for item in roles], [role.pk, earlier_role.pk])
        self.assertContains(response, "https://www.carroll.edu")
        self.assertContains(response, 'href="https://www.carroll.edu"')
        self.assertContains(response, "406-447-4300")
        self.assertContains(response, 'id="role-website-')
        self.assertContains(response, 'id="role-phone-')
        self.assertContains(response, "1 Main St")
        self.assertContains(response, "Suite 200")
        self.assertContains(response, ">City<", html=False)
        self.assertContains(response, "Montana")
        self.assertContains(response, ">State<", html=False)
        self.assertContains(response, "59601")
        self.assertContains(response, "Copy Address")
        self.assertContains(response, "Show Address")
        self.assertNotContains(response, "Copy Location")
        self.assertNotContains(response, "Helena, MT")
        self.assertContains(response, 'id="role-street-1-')
        self.assertContains(response, 'id="role-street-2-')
        self.assertContains(response, 'id="role-city-')
        self.assertContains(response, 'id="role-state-name-')
        self.assertContains(response, 'id="role-postal-code-')
        self.assertContains(response, "August 2024 - March 2026")
        self.assertContains(response, "Show Dates")
        self.assertContains(response, "August 1, 2024")
        self.assertContains(response, "March 1, 2026")
        self.assertContains(response, 'id="role-start-month-')
        self.assertContains(response, 'id="role-start-day-')
        self.assertContains(response, 'id="role-start-year-')
        self.assertContains(response, 'id="role-end-month-')
        self.assertContains(response, 'id="role-end-day-')
        self.assertContains(response, 'id="role-end-year-')
        self.assertContains(response, "Led reporting and analytics projects.")
        self.assertContains(response, "<li>First task</li>", html=True)
        self.assertContains(response, "<li>Second task</li>", html=True)
        self.assertContains(response, "Python, SQL")
        self.assertContains(response, 'class="utility-skill-grid"')
        self.assertContains(response, 'id="role-skill-')
        self.assertContains(response, "Position ended.")
        self.assertContains(response, "Ending pay: $72,000.00")
        self.assertContains(response, "Pay frequency: Monthly")
        self.assertNotContains(response, "Starting pay: $0.00")
        self.assertContains(response, "Supervisor Name")
        self.assertContains(response, "boss@example.com")
        self.assertContains(response, "555-123-4567")
        self.assertContains(response, 'class="copy-button supervisor-toggle-button"')
        self.assertContains(response, 'id="role-supervisor-details-')
        self.assertContains(response, 'id="role-supervisor-')
        self.assertContains(response, 'id="role-supervisor-title-')
        self.assertContains(response, 'id="role-supervisor-email-')
        self.assertContains(response, 'id="role-supervisor-phone-')
        self.assertContains(response, "Description:\nLed reporting and analytics projects.", html=False)
        self.assertContains(response, "Responsibilities:\n- First task\n- Second task", html=False)
        self.assertContains(response, "Skills:\nPython, SQL", html=False)
        self.assertContains(
            response,
            "Website: https://www.carroll.edu\nPhone: 406-447-4300",
            html=False,
        )
        self.assertContains(
            response,
            "Pay:\nEnding pay: $72,000.00\nPay frequency: Monthly",
            html=False,
        )
        self.assertContains(
            response,
            "Supervisor Name | Director | boss@example.com | 555-123-4567",
            html=False,
        )

    def test_residencies_page_shows_reverse_chronological_address_history(self) -> None:
        """Verifies the expected behavior."""
        earlier_residency = Residency.objects.create(
            address=self.address,
            start_date="2022-01-01",
            end_date="2024-01-01",
            notes="Earlier residence.",
        )
        newer_residency = Residency.objects.create(
            address=self.address,
            start_date="2024-08-01",
            end_date="2026-03-01",
            notes="Most recent residence.",
        )

        response = self.client.get(reverse("residencies"))

        self.assertEqual(response.status_code, 200)
        residencies = list(response.context["residencies"])
        self.assertEqual([item.pk for item in residencies], [newer_residency.pk, earlier_residency.pk])
        self.assertContains(response, "Residence history in reverse chronological order")
        self.assertContains(response, "Copy All")
        self.assertContains(response, "Show Address")
        self.assertContains(response, "Show Dates")
        self.assertContains(response, "Copy Address")
        self.assertContains(response, "1 Main St")
        self.assertContains(response, "Suite 200")
        self.assertContains(response, ">City<", html=False)
        self.assertContains(response, "Montana")
        self.assertContains(response, ">State<", html=False)
        self.assertContains(response, "59601")
        self.assertContains(response, 'id="residency-street-1-')
        self.assertContains(response, 'id="residency-street-2-')
        self.assertContains(response, 'id="residency-city-')
        self.assertContains(response, 'id="residency-state-name-')
        self.assertContains(response, 'id="residency-postal-code-')
        self.assertContains(response, "August 2024 - March 2026")
        self.assertContains(response, "August 1, 2024")
        self.assertContains(response, "March 1, 2026")
        self.assertContains(response, 'id="residency-start-month-')
        self.assertContains(response, 'id="residency-start-day-')
        self.assertContains(response, 'id="residency-start-year-')
        self.assertContains(response, 'id="residency-end-month-')
        self.assertContains(response, 'id="residency-end-day-')
        self.assertContains(response, 'id="residency-end-year-')
        self.assertContains(response, "Most recent residence.")
        self.assertContains(response, "Address:\n1 Main St\nSuite 200\nHelena, MT 59601", html=False)
        self.assertContains(response, "Notes:\nMost recent residence.", html=False)

    def test_projects_page_uses_ordered_tasks_and_complete_project_fields(self) -> None:
        """Verifies the expected behavior."""
        project = Project.objects.create(
            title="Career Portal",
            short_description="A concise summary.",
            description="A longer project description.",
            start_date="2025-01-01",
            end_date="2025-06-01",
            resume_ready=False,
            github_url="https://github.com/example/career-portal",
            live_url="https://career.example.com",
            sort_order=2,
        )
        earlier_project = Project.objects.create(
            title="Earlier Project",
            sort_order=1,
        )
        project.skills.set([self.sql_skill, self.python_skill])
        ProjectTask.objects.create(project=project, description="Second project task", sort_order=2)
        ProjectTask.objects.create(project=project, description="First project task", sort_order=1)

        response = self.client.get(reverse("projects"))

        self.assertEqual(response.status_code, 200)
        projects = list(response.context["projects"])
        self.assertEqual([item.pk for item in projects], [earlier_project.pk, project.pk])
        self.assertContains(response, 'id="project-details-')
        self.assertContains(response, ">Show<", html=False)
        self.assertContains(response, "January 2025 - June 2025")
        self.assertContains(response, "Show Dates")
        self.assertContains(response, "January 1, 2025")
        self.assertContains(response, "June 1, 2025")
        self.assertContains(response, 'id="project-start-month-')
        self.assertContains(response, 'id="project-start-day-')
        self.assertContains(response, 'id="project-start-year-')
        self.assertContains(response, 'id="project-end-month-')
        self.assertContains(response, 'id="project-end-day-')
        self.assertContains(response, 'id="project-end-year-')
        self.assertContains(response, "A concise summary.")
        self.assertContains(response, "A longer project description.")
        self.assertContains(response, "https://github.com/example/career-portal")
        self.assertContains(response, "https://career.example.com")
        self.assertContains(response, "<li>First project task</li>", html=True)
        self.assertContains(response, "<li>Second project task</li>", html=True)
        self.assertContains(response, "Python, SQL")
        self.assertContains(response, 'class="utility-skill-grid"')
        self.assertContains(response, 'id="project-skill-')
        self.assertContains(response, "Short description:\nA concise summary.", html=False)
        self.assertContains(response, "Tasks:\n- First project task\n- Second project task", html=False)

    def test_courses_page_uses_sort_order_and_related_education(self) -> None:
        """Verifies the expected behavior."""
        later_course = Course.objects.create(
            education=self.education,
            title="Advanced Analytics",
            code="DS 610",
            description="Applied analytics course.",
            grade="A",
            sort_order=2,
        )
        earlier_course = Course.objects.create(
            education=self.education,
            title="Intro to Data",
            code="DS 500",
            sort_order=1,
        )
        later_course.skills.set([self.research_skill, self.python_skill])

        response = self.client.get(reverse("courses"))

        self.assertEqual(response.status_code, 200)
        courses = list(response.context["courses"])
        course_groups = response.context["course_groups"]
        self.assertEqual([item.pk for item in courses], [earlier_course.pk, later_course.pk])
        self.assertEqual(len(course_groups), 1)
        self.assertEqual(course_groups[0]["program"], "Master of Science, Data Science")
        self.assertEqual(course_groups[0]["degree"], "Master of Science")
        self.assertEqual(course_groups[0]["field_of_study"], "Data Science")
        self.assertEqual(course_groups[0]["date_range"], "August 2023 - May 2025")
        self.assertEqual(course_groups[0]["start_date"], "August 15, 2023")
        self.assertEqual(course_groups[0]["end_date"], "May 20, 2025")
        self.assertEqual(course_groups[0]["gpa"], "3.95")
        self.assertEqual(course_groups[0]["honors"], "Graduate Honors")
        self.assertEqual(
            course_groups[0]["description"],
            "Focused on advanced analytics and machine learning.",
        )
        self.assertEqual(
            [item.pk for item in course_groups[0]["courses"]],
            [earlier_course.pk, later_course.pk],
        )
        self.assertContains(response, 'class="copy-button course-group-toggle-button"')
        self.assertContains(response, 'id="course-group-')
        self.assertContains(response, 'class="copy-button course-list-toggle-button"')
        self.assertContains(response, 'id="course-list-')
        self.assertContains(response, ">Courses<", html=False)
        self.assertContains(response, 'id="course-details-')
        self.assertContains(response, 'id="program-school-')
        self.assertContains(response, "Helena")
        self.assertContains(response, "Montana")
        self.assertContains(response, 'id="program-city-')
        self.assertContains(response, 'id="program-state-')
        self.assertContains(response, ">Show<", html=False)
        self.assertContains(response, "DS 610")
        self.assertContains(response, "State University")
        self.assertContains(response, "Master of Science, Data Science")
        self.assertContains(response, "Master of Science")
        self.assertContains(response, "Data Science")
        self.assertContains(response, "August 2023 - May 2025")
        self.assertContains(response, "August 15, 2023")
        self.assertContains(response, "May 20, 2025")
        self.assertContains(response, "3.95")
        self.assertContains(response, "Graduate Honors")
        self.assertContains(response, "Show Dates")
        self.assertContains(response, 'id="program-degree-')
        self.assertContains(response, 'id="program-field-of-study-')
        self.assertContains(response, 'id="program-gpa-')
        self.assertContains(response, 'id="program-honors-')
        self.assertContains(response, 'id="program-description-')
        self.assertContains(response, 'id="program-start-month-')
        self.assertContains(response, 'id="program-start-day-')
        self.assertContains(response, 'id="program-start-year-')
        self.assertContains(response, 'id="program-end-month-')
        self.assertContains(response, 'id="program-end-day-')
        self.assertContains(response, 'id="program-end-year-')
        self.assertContains(
            response,
            "Focused on advanced analytics and machine learning.",
        )
        self.assertContains(response, "Applied analytics course.")
        self.assertContains(response, "A")
        self.assertContains(response, "Python, Research")
        self.assertContains(response, 'class="utility-skill-grid"')
        self.assertContains(response, 'id="course-skill-')
        self.assertContains(response, "Program:\nMaster of Science, Data Science", html=False)


class PlatformPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_platforms_page_paginates_one_platform_with_arrow_navigation(self) -> None:
        """Verifies the expected behavior."""
        first_platform = Platform.objects.create(
            name="Alpha Platform",
            url="https://alpha.example.com",
        )
        second_platform = Platform.objects.create(
            name="Beta Platform",
            url="https://beta.example.com",
        )

        first_page = self.client.get(reverse("platforms"))

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.context["page_obj"].paginator.per_page, 1)
        self.assertContains(first_page, first_platform.name)
        self.assertEqual(first_page.context["selected_platform"], first_platform)
        self.assertContains(first_page, "Platform 1 of 2")
        self.assertContains(
            first_page,
            f'?page=2\" aria-label="Next platform"',
            html=False,
        )

        second_page = self.client.get(reverse("platforms"), {"page": 2})

        self.assertContains(second_page, second_platform.name)
        self.assertEqual(second_page.context["selected_platform"], second_platform)
        self.assertContains(second_page, "Platform 2 of 2")
        self.assertContains(
            second_page,
            f'?page=1\" aria-label="Previous platform"',
            html=False,
        )

    def test_platform_search_form_selects_a_platform_from_the_filtered_datalist(self) -> None:
        """Verifies the platform search form selects the requested platform."""
        first_platform = Platform.objects.create(name="Alpha Platform")
        selected_platform = Platform.objects.create(name="Beta Platform")

        default_response = self.client.get(reverse("platforms"))
        response = self.client.get(
            reverse("platforms"),
            {"platform_id": selected_platform.pk},
        )

        self.assertIsNone(default_response.context["searched_platform"])
        self.assertContains(
            default_response,
            'id="platform-search"\n        type="text"\n        list="platform-search-options"\n        value=""',
            html=False,
        )
        self.assertContains(response, "Search Platform")
        self.assertContains(response, 'id="platform-search"', html=False)
        self.assertContains(response, 'data-dashlane-ignore="true"', html=False)
        self.assertContains(response, 'autocomplete="new-password"', html=False)
        self.assertContains(
            response,
            f'<option value="{selected_platform.name} (0.50)" data-platform-id="{selected_platform.pk}">',
            html=False,
        )
        self.assertEqual(response.context["selected_platform"], selected_platform)
        self.assertNotEqual(response.context["selected_platform"], first_platform)

    def test_platforms_page_shows_add_delete_column_and_buttons(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(
            name="Alpha Platform",
            url="https://alpha.example.com",
        )

        response = self.client.get(reverse("platforms"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<title>Platforms</title>", html=False)
        self.assertContains(response, "<h1>Platforms</h1>", html=False)
        self.assertContains(response, "Delete")
        self.assertContains(response, "<th>Save</th>", html=False)
        self.assertContains(response, "Job Search Enabled")
        self.assertContains(response, "Observation Count")
        self.assertContains(response, "Success Count")
        self.assertContains(response, "Success Probability")
        self.assertNotContains(response, "Max Skills")
        self.assertContains(response, 'name="form-0-job_search_enabled"', html=False)
        self.assertContains(response, 'id="open-add-platform-modal"', html=False)
        self.assertContains(response, 'id="add-platform-modal"', html=False)
        self.assertContains(response, 'name="add_platform" value="1"', html=False)
        self.assertContains(response, 'name="new-name"', html=False)
        self.assertContains(response, 'data-dashlane-ignore="true"', html=False)
        self.assertContains(response, f'name="delete_platform" value="{platform.pk}"', html=False)
        self.assertNotContains(response, 'name="form-0-DELETE"', html=False)
        self.assertNotContains(response, ">New<", html=False)

    def test_add_platform_modal_shows_validation_errors(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.post(
            reverse("platforms"),
            data={
                "page": "1",
                "new-name": "",
                "add_platform": "1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        self.assertNotContains(
            response,
            'id="add-platform-modal" class="platform-add-modal" role="dialog" aria-modal="true" aria-labelledby="add-platform-modal-title" hidden',
            html=False,
        )

    def test_platforms_page_shows_only_current_platform_search_paths(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(
            name="Alpha Platform",
            url="https://alpha.example.com",
        )
        other_platform = Platform.objects.create(
            name="Beta Platform",
            url="https://beta.example.com",
        )
        matching_term = SearchTerm.objects.create(term="Python")
        other_term = SearchTerm.objects.create(term="Django")
        SearchPath.objects.create(platform=platform, search_term=matching_term)
        SearchPath.objects.create(platform=other_platform, search_term=other_term)

        response = self.client.get(reverse("platforms"))

        self.assertContains(response, "Job Search Paths")
        self.assertContains(response, "Observation Count")
        self.assertContains(response, "Success Count")
        self.assertContains(response, "Success Probability")
        self.assertContains(response, "Python")
        self.assertNotContains(response, "Django")
        self.assertContains(response, "0.50")
        self.assertContains(
            response,
            f'data-target="edit-platform-search-path-modal-{SearchPath.objects.get(platform=platform).pk}"',
            html=False,
        )
        search_path = response.context["platform_search_paths"][0]
        self.assertEqual(search_path.page_observation_count, 0)
        self.assertEqual(search_path.page_success_count, 0)

    def test_platform_search_path_edit_saves_only_the_current_platform_path(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(name="Alpha Platform")
        search_path = SearchPath.objects.create(platform=platform)

        response = self.client.post(
            reverse("platforms"),
            data={
                "page": "1",
                "platform-search-path-%s-id" % search_path.pk: str(search_path.pk),
                "platform-search-path-%s-url" % search_path.pk: "https://jobs.example.com",
                "platform-search-path-%s-active" % search_path.pk: "on",
                "save_platform_search_path": str(search_path.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('platforms')}?page=1")
        search_path.refresh_from_db()
        self.assertEqual(search_path.url, "https://jobs.example.com")
        self.assertTrue(search_path.active)

    def test_platform_search_paths_sort_by_success_probability_descending(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(name="Alpha Platform")
        lower_probability_path = SearchPath.objects.create(
            platform=platform,
            search_term=SearchTerm.objects.create(term="Django"),
        )
        higher_probability_path = SearchPath.objects.create(
            platform=platform,
            search_term=SearchTerm.objects.create(term="Python"),
        )
        job_posting = JobPosting.objects.create(
            title="Engineer",
            company_name="Example",
        )
        SearchObservation.objects.create(
            search_path=higher_probability_path,
            job_posting=job_posting,
            complete=True,
        )
        SearchObservation.objects.create(
            search_path=higher_probability_path,
            job_posting=job_posting,
            complete=True,
        )

        response = self.client.get(reverse("platforms"))
        content = response.content.decode()

        self.assertLess(content.index("Python"), content.index("Django"))
        self.assertEqual(lower_probability_path.platform_id, platform.pk)

    def test_platforms_save_updates_existing_rows_without_creating_top_row(self) -> None:
        """Verifies the expected behavior."""
        existing_platform = Platform.objects.create(
            name="Alpha Platform",
            url="https://alpha.example.com",
        )

        response = self.client.post(
            reverse("platforms"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "form-0-id": str(existing_platform.pk),
                "form-0-name": "Alpha Platform Updated",
                "form-0-url": "https://updated.example.com",
                "form-0-job_search_enabled": "on",
                "new-name": "Should Not Save",
                "new-url": "https://ignored.example.com",
            },
        )

        self.assertRedirects(response, f"{reverse('platforms')}?page=1")
        existing_platform.refresh_from_db()
        self.assertEqual(existing_platform.name, "Alpha Platform Updated")
        self.assertEqual(existing_platform.url, "https://updated.example.com")
        self.assertTrue(existing_platform.job_search_enabled)
        self.assertFalse(Platform.objects.filter(name="Should Not Save").exists())

    def test_platforms_add_button_creates_platform(self) -> None:
        """Verifies the expected behavior."""
        skill = Skill.objects.create(name="Python", type="Language")
        first_feature = Feature.objects.create(name="Auth")
        second_feature = Feature.objects.create(name="Billing")
        active_search_term = SearchTerm.objects.create(term="Python")
        inactive_search_term = SearchTerm.objects.create(term="Inactive", active=False)

        response = self.client.post(
            reverse("platforms"),
            data={
                "form-TOTAL_FORMS": "0",
                "form-INITIAL_FORMS": "0",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "new-name": "Beta Platform",
                "new-url": "https://beta.example.com",
                "new-job_search_enabled": "on",
                "add_platform": "1",
            },
        )

        created_platform = Platform.objects.get(name="Beta Platform")
        self.assertRedirects(response, f"{reverse('platforms')}?page=1")
        self.assertEqual(created_platform.url, "https://beta.example.com")
        self.assertTrue(
            SearchPath.objects.filter(
                platform=created_platform,
                company__isnull=True,
                search_term=active_search_term,
            ).exists()
        )
        self.assertFalse(
            SearchPath.objects.filter(
                platform=created_platform,
                search_term=inactive_search_term,
            ).exists()
        )
        self.assertTrue(
            PlatformSkill.objects.filter(platform=created_platform, skill=skill).exists()
        )
        self.assertEqual(
            set(
                PlatformFeature.objects.filter(platform=created_platform).values_list(
                    "feature_id",
                    flat=True,
                )
            ),
            {first_feature.pk, second_feature.pk},
        )

    def test_platforms_delete_button_removes_existing_platform(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(
            name="Alpha Platform",
            url="https://alpha.example.com",
        )

        response = self.client.post(
            reverse("platforms"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "form-0-id": str(platform.pk),
                "form-0-name": platform.name,
                "form-0-url": platform.url,
                "delete_platform": str(platform.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('platforms')}?page=1")
        self.assertFalse(Platform.objects.filter(pk=platform.pk).exists())


class ProfessionalPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(self.administrator)

    def test_professional_reverse_connections_use_professional_relation(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        connection = ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 9, 12),
        )

        response = self.client.get(
            reverse("professionals"),
            {"professional_id": professional.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(professional.connects.all()), [connection])
        self.assertContains(response, "Ada Lovelace")

    def test_professionals_page_shows_modal_add_form_and_existing_cards(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(
            name="Ada Lovelace",
            linkedin_url="https://www.linkedin.com/in/ada-lovelace",
            email="ada@example.com",
            wait=timedelta(days=15),
        )

        response = self.client.get(reverse("professionals"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<title>Professionals</title>", html=False)
        self.assertContains(response, "Add Professional")
        self.assertContains(response, "Professional 1 of 1")
        self.assertContains(response, 'id="professional-add-modal"', html=False)
        self.assertContains(response, 'data-target="professional-add-modal"', html=False)
        self.assertContains(response, 'class="close-professional-modal"', html=False)
        self.assertContains(response, '<table class="project-results">', html=False)
        self.assertContains(response, "<th>Name</th>", html=False)
        self.assertContains(response, "<th>Wait</th>", html=False)
        self.assertContains(response, "<th>Average Rating</th>", html=False)
        self.assertContains(response, "<th>Invite Success</th>", html=False)
        self.assertContains(response, "<th>Invite Due</th>", html=False)
        self.assertContains(response, "<th>Connect Due</th>", html=False)
        self.assertContains(response, "<th>Invite</th>", html=False)
        self.assertContains(response, "<th>Send Invite</th>", html=False)
        self.assertContains(response, "<th>Pass</th>", html=False)
        self.assertContains(response, "<th>Edit</th>", html=False)
        self.assertContains(response, 'name="new-name"', html=False)
        self.assertContains(response, 'name="new-linkedin_url"', html=False)
        self.assertContains(response, 'name="new-email"', html=False)
        self.assertContains(response, 'name="new-phone"', html=False)
        self.assertContains(response, 'autocomplete="new-password"', count=14, html=False)
        self.assertContains(response, 'class="autofill-blocked"', count=15, html=False)
        self.assertContains(response, 'readonly="readonly"', count=15, html=False)
        self.assertContains(response, 'data-form-type="other"', count=15, html=False)
        self.assertContains(response, 'name="new-connection-invite_date" autocomplete="off"', html=False)
        self.assertContains(response, 'data-lpignore="true"', count=1, html=False)
        self.assertContains(response, 'name="new-linkedin_url" autocomplete="off"', html=False)
        self.assertContains(response, 'name="new-wait_0"', html=False)
        self.assertContains(response, 'name="add_professional" value="1"', html=False)
        self.assertContains(response, ">Submit<", html=False)
        self.assertContains(
            response,
            f'data-target="professional-edit-modal-{professional.pk}"',
            html=False,
        )
        self.assertContains(response, f'id="professional-edit-modal-{professional.pk}"')
        self.assertContains(response, f'name="save_professional" value="{professional.pk}"')
        self.assertContains(response, ">Save<", html=False)
        self.assertContains(
            response,
            f'name="delete_professional" value="{professional.pk}"',
            html=False,
        )
        self.assertContains(response, f'href="{professional.linkedin_url}"')
        self.assertContains(
            response,
            f'name="invite_professional" value="{professional.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'name="pass_professional" value="{professional.pk}"',
            html=False,
        )
        self.assertContains(response, "0.5 months")
        self.assertNotContains(response, "15 days")
        self.assertContains(response, '<tr style="background: #f4cccc;">', html=False)

    def test_professionals_wait_column_displays_months(self) -> None:
        """Verifies the expected behavior."""
        Professional.objects.create(
            name="Ada Lovelace",
            wait=timedelta(days=15),
        )

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, "0.5 months")
        self.assertNotContains(response, "15 days")

    def test_professionals_page_shows_cc_button_for_carroll_connect_url(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(
            name="Ada Lovelace",
            carrollconnect_url="https://carrollconnect.example.com/ada",
        )

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, "<th>CC</th>", html=False)
        self.assertContains(
            response,
            f'href="{professional.carrollconnect_url}"',
            html=False,
        )
        self.assertContains(response, ">CC</a>", html=False)

    def test_professionals_add_button_creates_professional(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.post(
            reverse("professionals"),
            data={
                "form-TOTAL_FORMS": "0",
                "form-INITIAL_FORMS": "0",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "new-name": "Grace Hopper",
                "new-linkedin_url": "https://www.linkedin.com/in/grace-hopper",
                "new-carrollconnect_url": "https://carrollconnect.example.com/grace",
                "new-email": "grace@example.com",
                "new-phone": "555-0100",
                "new-wait_0": "0",
                "new-wait_1": "2",
                "new-wait_2": "1",
                "add_professional": "1",
            },
        )

        professional = Professional.objects.get(name="Grace Hopper")
        self.assertRedirects(
            response,
            f"{reverse('professionals')}?page=1&professional_id={professional.pk}",
        )
        self.assertEqual(professional.email, "grace@example.com")
        self.assertEqual(professional.phone, "555-0100")
        self.assertEqual(
            professional.carrollconnect_url,
            "https://carrollconnect.example.com/grace",
        )
        self.assertEqual(str(professional.wait), "15 days, 0:00:00")

    def test_professionals_search_displays_selected_professional(self) -> None:
        """Verifies the expected behavior."""
        first_professional = Professional.objects.create(name="Ada Lovelace")
        selected_professional = Professional.objects.create(name="Grace Hopper")

        response = self.client.get(
            reverse("professionals"),
            {"professional_id": selected_professional.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_filtered"])
        self.assertEqual(
            [professional.pk for professional in response.context["professionals"]],
            [selected_professional.pk],
        )
        self.assertContains(response, "Search Professional")
        self.assertContains(response, 'id="professional-search"', html=False)
        self.assertContains(response, 'list="professional-search-options"', html=False)
        self.assertContains(
            response,
            f'data-professional-id="{first_professional.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'data-professional-id="{selected_professional.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'name="professional_id" value="{selected_professional.pk}"',
            html=False,
        )
        self.assertNotContains(response, "Professional 1 of 2")

    def test_professionals_page_displays_current_professionals_companies(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        company = Company.objects.create(
            name="Analytical Engines",
            website="https://analytical-engines.example.com",
            linkedin_url="https://www.linkedin.com/company/analytical-engines",
            email="hello@analytical-engines.example.com",
            phone="555-0100",
        )
        professional.companies.add(company)

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, '<h2 style="margin: 0;">Companies</h2>', html=False)
        self.assertContains(
            response,
            'data-target="companies-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, 'id="companies-section-body" class="hidden"', html=False)
        self.assertContains(response, '<th>LinkedIn</th>', html=False)
        self.assertContains(
            response,
            f'href="{company.website}"',
            html=False,
        )
        self.assertContains(
            response,
            f"window.open('{company.linkedin_url}', '_blank', 'noopener,noreferrer')",
            html=False,
        )
        self.assertContains(response, company.email)
        self.assertContains(response, company.phone)
        self.assertContains(response, "<th>Remove</th>", html=False)
        self.assertContains(
            response,
            f'name="remove_company" value="{professional.pk}"',
            html=False,
        )

    def test_professionals_page_removes_company_from_current_professional(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        company = Company.objects.create(name="Analytical Engines")
        professional.companies.add(company)

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "professional_id": str(professional.pk),
                "company_id": str(company.pk),
                "remove_company": str(professional.pk),
            },
        )

        self.assertRedirects(
            response,
            f"{reverse('professionals')}?page=1&professional_id={professional.pk}",
        )
        self.assertFalse(professional.companies.filter(pk=company.pk).exists())
        self.assertTrue(Company.objects.filter(pk=company.pk).exists())

    def test_professionals_page_adds_company_to_current_professional(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        company = Company.objects.create(name="Analytical Engines")

        page_response = self.client.get(reverse("professionals"))
        self.assertContains(page_response, 'id="add-company-toggle"', html=False)
        self.assertContains(page_response, 'id="add-company-menu"', html=False)
        self.assertContains(page_response, ">Add Existing<", html=False)
        self.assertContains(
            page_response,
            'data-target="professional-add-company-modal"',
            html=False,
        )
        self.assertContains(
            page_response,
            f'<option value="{company.pk}">{company.name}</option>',
            html=False,
        )

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "company_id": str(company.pk),
                "add_company": str(professional.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(list(professional.companies.all()), [company])

    def test_professionals_page_creates_and_links_new_company(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        active_search_term = SearchTerm.objects.create(term="Python")

        page_response = self.client.get(reverse("professionals"))
        self.assertNotContains(page_response, 'name="new-company-address"', html=False)
        self.assertContains(
            page_response,
            'name="new-company-email" autocomplete="new-password"',
            html=False,
        )
        self.assertContains(
            page_response,
            'name="new-company-phone" autocomplete="new-password"',
            html=False,
        )
        self.assertContains(
            page_response,
            'name="new-company-description" cols="40" rows="3" style="width: 20rem;"',
            html=False,
        )

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-company-name": "Analytical Engines",
                "new-company-website": "https://analytical-engines.example.com",
                "new-company-linkedin_url": "https://www.linkedin.com/company/analytical-engines",
                "new-company-email": "hello@analytical-engines.example.com",
                "new-company-phone": "555-0100",
                "new-company-description": "Computing machinery.",
                "new-company-job_search_enabled": "on",
                "new-company-supports_job_search_terms": "on",
                "add_new_company": str(professional.pk),
            },
        )

        company = Company.objects.get(name="Analytical Engines")
        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(list(professional.companies.all()), [company])
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term=active_search_term).exists()
        )

    def test_professionals_page_displays_current_professionals_referrals(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        referral = Professional.objects.create(
            name="Grace Hopper",
            linkedin_url="https://www.linkedin.com/in/grace-hopper",
            email="grace@example.com",
            phone="555-0101",
        )
        professional.referrals.add(referral)

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, '<h2 style="margin: 0;">Referrals</h2>', html=False)
        self.assertContains(
            response,
            'data-target="referrals-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, 'id="referrals-section-body" class="hidden"', html=False)
        self.assertContains(
            response,
            f'href="{reverse("professionals")}?professional_id={referral.pk}"',
            html=False,
        )
        self.assertContains(response, "<th>LinkedIn URL</th>", html=False)
        self.assertContains(response, f'href="{referral.linkedin_url}"', html=False)
        self.assertContains(response, referral.email)
        self.assertContains(response, referral.phone)

    def test_professionals_page_adds_existing_referral(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        referral = Professional.objects.create(name="Grace Hopper")

        page_response = self.client.get(reverse("professionals"))
        self.assertContains(page_response, 'id="add-referral-toggle"', html=False)
        self.assertContains(page_response, 'id="add-referral-menu"', html=False)
        self.assertContains(page_response, ">Add Existing<", html=False)
        self.assertContains(
            page_response,
            'data-target="professional-add-referral-modal"',
            html=False,
        )

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "referral_id": str(referral.pk),
                "add_referral": str(professional.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(list(professional.referrals.all()), [referral])

    def test_professionals_page_creates_and_links_new_referral(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-referral-name": "Grace Hopper",
                "new-referral-linkedin_url": "https://www.linkedin.com/in/grace-hopper",
                "new-referral-email": "grace@example.com",
                "new-referral-phone": "555-0101",
                "new-referral-wait_0": "0",
                "new-referral-wait_1": "2",
                "new-referral-wait_2": "1",
                "add_new_referral": str(professional.pk),
            },
        )

        referral = Professional.objects.get(name="Grace Hopper")
        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(list(professional.referrals.all()), [referral])
        self.assertEqual(referral.phone, "555-0101")

    def test_professionals_page_displays_current_professionals_referrers(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        referrer = Professional.objects.create(
            name="Grace Hopper",
            linkedin_url="https://www.linkedin.com/in/grace-hopper",
            email="grace@example.com",
            phone="555-0101",
        )
        referrer.referrals.add(professional)

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, '<h2 style="margin: 0;">Referred By</h2>', html=False)
        self.assertContains(
            response,
            'data-target="referred-by-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, 'id="referred-by-section-body" class="hidden"', html=False)
        self.assertContains(
            response,
            f'href="{reverse("professionals")}?professional_id={referrer.pk}"',
            html=False,
        )
        self.assertContains(response, f'href="{referrer.linkedin_url}"', html=False)
        self.assertContains(response, referrer.email)
        self.assertContains(response, referrer.phone)

    def test_professionals_page_adds_existing_referrer(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        referrer = Professional.objects.create(name="Grace Hopper")

        page_response = self.client.get(reverse("professionals"))
        self.assertContains(page_response, 'id="add-referrer-toggle"', html=False)
        self.assertContains(page_response, 'id="add-referrer-menu"', html=False)
        self.assertContains(
            page_response,
            'data-target="professional-add-referrer-modal"',
            html=False,
        )

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "referrer_id": str(referrer.pk),
                "add_referrer": str(professional.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(list(professional.referred_by.all()), [referrer])

    def test_professionals_page_creates_and_links_new_referrer(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-referrer-name": "Grace Hopper",
                "new-referrer-linkedin_url": "https://www.linkedin.com/in/grace-hopper",
                "new-referrer-email": "grace@example.com",
                "new-referrer-phone": "555-0101",
                "new-referrer-wait_0": "0",
                "new-referrer-wait_1": "2",
                "new-referrer-wait_2": "1",
                "add_new_referrer": str(professional.pk),
            },
        )

        referrer = Professional.objects.get(name="Grace Hopper")
        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(list(professional.referred_by.all()), [referrer])

    def test_professionals_page_shows_current_professionals_invitations(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        other_professional = Professional.objects.create(name="Grace Hopper")
        older_invitation = ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 8, 1),
            notes="Older invitation",
        )
        newer_invitation = ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 8, 2),
            notes="Newer invitation",
        )
        ProfessionalConnect.objects.create(
            professional=professional,
            meeting_at=timezone.make_aware(datetime(2026, 8, 3, 9, 0)),
            notes="No invitation",
        )
        ProfessionalConnect.objects.create(
            professional=other_professional,
            invite_date=date(2026, 8, 4),
            notes="Other professional invitation",
        )

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, '<h2 style="margin: 0;">Connections</h2>', html=False)
        self.assertContains(response, "<th>Status</th>", html=False)
        self.assertContains(response, "<th>Edit</th>", html=False)
        self.assertContains(
            response,
            f'data-target="invitation-edit-modal-{newer_invitation.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'name="invitation-{newer_invitation.pk}-invite_date" value="2026-08-02" autocomplete="off"',
            html=False,
        )
        self.assertContains(response, 'data-lpignore="true"', count=3, html=False)
        self.assertContains(response, "Waiting For Response")
        self.assertContains(response, "Invited Again")
        self.assertContains(response, "Newer invi...")
        self.assertContains(response, "Older invi...")
        self.assertContains(
            response,
            f'name="delete_invitation" value="{newer_invitation.pk}"',
            html=False,
        )
        self.assertNotContains(response, "Sync to Google Calendar")
        self.assertContains(response, "No invitation")
        self.assertNotContains(response, "Other professional invitation")
        self.assertLess(
            response.content.find(b"Newer invi..."),
            response.content.find(b"Older invi..."),
        )
        self.assertEqual(
            list(response.context["invitations"]),
            [newer_invitation, older_invitation],
        )

    @patch("app.views.sync_professional_connect")
    def test_professionals_page_edits_current_professionals_invitation(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        invitation = ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 8, 1),
            notes="Initial notes",
        )
        mock_sync.return_value = {
            "meeting": {"status": "updated", "message": "Meeting updated."},
        }

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                f"invitation-{invitation.pk}-invite_date": "2026-08-02",
                f"invitation-{invitation.pk}-meeting_at": "2026-08-03T09:30",
                f"invitation-{invitation.pk}-rating": "5",
                f"invitation-{invitation.pk}-notes": "Updated notes",
                "save_invitation": str(invitation.pk),
            },
            follow=True,
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertContains(response, "Connection saved and synchronized to Google Calendar.")
        invitation.refresh_from_db()
        self.assertEqual(invitation.invite_date, date(2026, 8, 2))
        self.assertEqual(invitation.rating, 5)
        self.assertEqual(invitation.notes, "Updated notes")
        mock_sync.assert_called_once_with(invitation)

    @patch("app.views.sync_professional_connect")
    def test_professionals_page_keeps_connection_save_when_google_sync_fails(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        invitation = ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 8, 1),
            notes="Initial notes",
        )
        mock_sync.return_value = {
            "meeting": {"status": "error", "message": "Google API unavailable."},
        }

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                f"invitation-{invitation.pk}-invite_date": "2026-08-02",
                f"invitation-{invitation.pk}-meeting_at": "2026-08-03T09:30",
                f"invitation-{invitation.pk}-rating": "4",
                f"invitation-{invitation.pk}-notes": "Saved despite sync failure",
                "save_invitation": str(invitation.pk),
            },
            follow=True,
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertContains(
            response, "Connection saved, but Google Calendar sync failed."
        )
        invitation.refresh_from_db()
        self.assertEqual(invitation.rating, 4)
        self.assertEqual(invitation.notes, "Saved despite sync failure")

    def test_professionals_page_builds_notes_from_connections_newest_first(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 9, 1),
            notes="Old invite note",
        )
        ProfessionalConnect.objects.create(
            professional=professional,
            meeting_at=datetime(2026, 9, 3, 14, 30, tzinfo=UTC),
            notes="Meeting note",
        )
        ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 9, 5),
            notes="Newest invite note",
        )
        ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 9, 6),
            notes="   ",
        )

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, '<h2 style="margin: 0;">Notes</h2>', html=False)
        self.assertContains(
            response,
            'data-target="notes-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, 'id="notes-section-body" class="hidden"', html=False)
        self.assertContains(response, "2026-09-05")
        self.assertContains(response, "2026-09-03 14:30")
        self.assertContains(response, "2026-09-01")
        self.assertEqual(
            [note["notes"] for note in response.context["connection_notes"]],
            ["Newest invite note", "Meeting note", "Old invite note"],
        )

    def test_professionals_page_groups_directions_by_resolution_and_meeting_date(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        other_professional = Professional.objects.create(name="Grace Hopper")
        recent_connection = ProfessionalConnect.objects.create(
            professional=professional,
            meeting_at=datetime(2026, 9, 5, 14, 30, tzinfo=UTC),
        )
        older_connection = ProfessionalConnect.objects.create(
            professional=professional,
            meeting_at=datetime(2026, 9, 3, 9, 0, tzinfo=UTC),
        )
        undated_connection = ProfessionalConnect.objects.create(professional=professional)
        other_connection = ProfessionalConnect.objects.create(
            professional=other_professional,
            meeting_at=datetime(2026, 9, 6, 9, 0, tzinfo=UTC),
        )
        recent_unresolved = Direction.objects.create(
            connect=recent_connection,
            description="Recent unresolved direction",
        )
        older_unresolved = Direction.objects.create(
            connect=older_connection,
            description="Older unresolved direction",
        )
        undated_unresolved = Direction.objects.create(
            connect=undated_connection,
            description="Undated unresolved direction",
        )
        resolved = Direction.objects.create(
            connect=older_connection,
            description="Resolved direction",
            resolved=True,
        )
        Direction.objects.create(
            connect=other_connection,
            description="Other professional direction",
        )

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, '<h2 style="margin: 0;">Directions</h2>', html=False)
        self.assertContains(
            response,
            'data-target="directions-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, 'id="directions-section-body" class="hidden', html=False)
        self.assertContains(response, "<h3>Unresolved</h3>", html=False)
        self.assertContains(response, "<h3>Resolved</h3>", html=False)
        self.assertContains(response, "No meeting date")
        self.assertNotContains(response, "Other professional direction")
        self.assertEqual(
            response.context["unresolved_directions"],
            [recent_unresolved, older_unresolved, undated_unresolved],
        )
        self.assertEqual(response.context["resolved_directions"], [resolved])

        update_response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "direction_resolved": "on",
                "update_direction": str(recent_unresolved.pk),
            },
        )
        self.assertRedirects(update_response, f"{reverse('professionals')}?page=1")
        recent_unresolved.refresh_from_db()
        self.assertTrue(recent_unresolved.resolved)

    @patch("app.views.delete_meeting_event")
    def test_professionals_page_deletes_current_professionals_connection(
        self, mock_delete_meeting_event: Any
    ) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        invitation = ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 8, 1),
            google_meeting_event_id="google-event-id",
        )

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "delete_invitation": str(invitation.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertFalse(ProfessionalConnect.objects.filter(pk=invitation.pk).exists())
        mock_delete_meeting_event.assert_called_once()

    @patch("app.views.sync_professional_connect")
    def test_professionals_page_adds_connection_for_current_professional(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        mock_sync.return_value = {
            "meeting": {"status": "created", "message": "Meeting created."}
        }

        page_response = self.client.get(reverse("professionals"))
        self.assertContains(
            page_response,
            'data-target="connections-section-body">Show</button>',
            html=False,
        )
        self.assertContains(page_response, 'id="connections-section-body" class="hidden"', html=False)
        self.assertContains(page_response, 'data-target="connection-add-modal"', html=False)

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-connection-invite_date": "2026-09-01",
                "new-connection-meeting_at": "2026-09-02T09:30",
                "new-connection-rating": "5",
                "new-connection-notes": "New connection",
                "add_connection": str(professional.pk),
            },
        )

        connection = ProfessionalConnect.objects.get(professional=professional)
        self.assertEqual(connection.description, "Ian x Ada Lovelace")
        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertEqual(connection.invite_date, date(2026, 9, 1))
        self.assertEqual(connection.rating, 5)
        self.assertEqual(connection.notes, "New connection")
        self.assertEqual(
            timezone.localtime(connection.meeting_end, ZoneInfo("America/Denver")),
            datetime(2026, 9, 2, 10, 30, tzinfo=ZoneInfo("America/Denver")),
        )
        mock_sync.assert_called_once_with(connection)

    @patch("app.views.sync_professional_connect")
    def test_professionals_connection_form_preserves_explicit_meeting_end(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        mock_sync.return_value = {"meeting": {"status": "created"}}

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-connection-invite_date": "2026-09-02",
                "new-connection-meeting_at": "2026-09-02T09:30",
                "new-connection-meeting_end": "2026-09-02T11:15",
                "add_connection": str(professional.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        connection = ProfessionalConnect.objects.get(professional=professional)
        self.assertEqual(
            timezone.localtime(connection.meeting_end, ZoneInfo("America/Denver")),
            datetime(2026, 9, 2, 11, 15, tzinfo=ZoneInfo("America/Denver")),
        )
        mock_sync.assert_called_once_with(connection)

    @patch("app.views.sync_professional_connect")
    def test_professionals_connection_form_rejects_nonpositive_meeting_interval(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-connection-invite_date": "2026-09-02",
                "new-connection-meeting_at": "2026-09-02T09:30",
                "new-connection-meeting_end": "2026-09-02T09:00",
                "add_connection": str(professional.pk),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Meeting end must be after the meeting start.")
        self.assertContains(
            response,
            'name="new-connection-meeting_end" value="2026-09-02T09:00"',
            html=False,
        )
        self.assertFalse(ProfessionalConnect.objects.filter(professional=professional).exists())
        mock_sync.assert_not_called()

    @patch("app.views.sync_professional_connect")
    def test_professionals_connection_time_matches_connections_calendar(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        mock_sync.return_value = {
            "meeting": {"status": "created", "message": "Meeting created."}
        }

        self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "new-connection-invite_date": "2026-09-10",
                "new-connection-meeting_at": "2026-09-10T22:25",
                "add_connection": str(professional.pk),
            },
        )

        connection = ProfessionalConnect.objects.get(professional=professional)
        self.assertEqual(
            timezone.localtime(connection.meeting_at, ZoneInfo("America/Denver")),
            datetime(2026, 9, 10, 22, 25, tzinfo=ZoneInfo("America/Denver")),
        )
        calendar_event = self.client.get(reverse("connection_events")).json()[0]
        self.assertEqual(calendar_event["start"], "2026-09-10T22:25:00")

    def test_professionals_connections_table_uses_am_pm_for_meeting_time(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 9, 10),
            meeting_at=datetime(2026, 9, 10, 14, 25, tzinfo=UTC),
        )

        response = self.client.get(reverse("professionals"))

        self.assertContains(response, "2026-09-10 8:25 AM")

    def test_professionals_edit_existing_cards(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(
            name="Ada Lovelace",
            linkedin_url="https://www.linkedin.com/in/ada-lovelace",
            email="ada@example.com",
        )

        edit_response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                f"edit-{professional.pk}-name": "Ada Lovelace Updated",
                f"edit-{professional.pk}-linkedin_url": "https://www.linkedin.com/in/ada-updated",
                f"edit-{professional.pk}-email": "updated@example.com",
                f"edit-{professional.pk}-phone": "555-0100",
                f"edit-{professional.pk}-wait_0": "1",
                f"edit-{professional.pk}-wait_1": "0",
                f"edit-{professional.pk}-wait_2": "2",
                "save_professional": str(professional.pk),
            },
        )

        self.assertRedirects(edit_response, f"{reverse('professionals')}?page=1")
        professional.refresh_from_db()
        self.assertEqual(professional.name, "Ada Lovelace Updated")
        self.assertEqual(professional.email, "updated@example.com")
        self.assertEqual(professional.phone, "555-0100")
        self.assertEqual(str(professional.wait), "32 days, 0:00:00")

    def test_professionals_page_uses_latest_connection_dates(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(
            name="Ada Lovelace",
            wait=timedelta(days=15),
        )
        first_connected_at = timezone.make_aware(datetime(2026, 8, 1, 9, 30))
        last_connected_at = timezone.make_aware(datetime(2026, 8, 2, 10, 45))
        ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 7, 1),
            meeting_at=first_connected_at,
        )
        ProfessionalConnect.objects.create(
            professional=professional,
            invite_date=date(2026, 7, 15),
            meeting_at=last_connected_at,
        )

        response = self.client.get(reverse("professionals"))

        displayed_professional = list(response.context["professionals"])[0]
        self.assertEqual(displayed_professional.last_invited, date(2026, 7, 15))
        self.assertEqual(displayed_professional.last_connected, last_connected_at)
        self.assertEqual(displayed_professional.invite_due, date(2026, 8, 15))
        self.assertEqual(
            displayed_professional.connect_due,
            date(2026, 8, 17),
        )

    def test_professional_connect_due_uses_calendar_months(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(
            name="Jacob Pyrett",
            wait=timedelta(days=90),
        )
        ProfessionalConnect.objects.create(
            professional=professional,
            meeting_at=datetime(2026, 6, 13, 0, 0, tzinfo=ZoneInfo("America/Denver")),
        )

        self.assertEqual(professional.connect_due, date(2026, 9, 13))

    def test_professionals_page_calculates_average_rating(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        ProfessionalConnect.objects.create(professional=professional, rating=4)
        ProfessionalConnect.objects.create(professional=professional, rating=5)
        ProfessionalConnect.objects.create(professional=professional)

        response = self.client.get(reverse("professionals"))

        displayed_professional = list(response.context["professionals"])[0]
        self.assertEqual(displayed_professional.average_rating, 4.5)
        self.assertEqual(displayed_professional.average_rating_stars, "★★★★★")
        self.assertContains(response, "★★★★★")

    def test_professionals_page_calculates_invite_success(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")
        ProfessionalConnect.objects.create(
            professional=professional,
            meeting_at=timezone.make_aware(datetime(2026, 8, 1, 9, 0)),
        )
        ProfessionalConnect.objects.create(professional=professional)
        ProfessionalConnect.objects.create(professional=professional)

        response = self.client.get(reverse("professionals"))

        displayed_professional = list(response.context["professionals"])[0]
        self.assertAlmostEqual(displayed_professional.invite_success, 100 / 3)
        self.assertContains(response, "33.3%")

    def test_professionals_page_calculates_invite_without_database_field(self) -> None:
        """Verifies the expected behavior."""
        never_invited = Professional.objects.create(name="Never Invited")
        overdue_invite = Professional.objects.create(name="Overdue Invite")
        current_connect = Professional.objects.create(
            name="Current Connect",
            wait=timedelta(days=1),
        )
        future_connect = Professional.objects.create(
            name="Future Connect",
            wait=timedelta(days=30),
        )
        current_date = timezone.localdate()
        current_datetime = timezone.now()
        attended_at = current_datetime - timedelta(days=2)

        ProfessionalConnect.objects.create(
            professional=overdue_invite,
            invite_date=current_date - timedelta(days=35),
        )
        ProfessionalConnect.objects.create(
            professional=current_connect,
            invite_date=current_date - timedelta(days=3),
            meeting_at=attended_at,
        )
        ProfessionalConnect.objects.create(
            professional=future_connect,
            invite_date=current_date - timedelta(days=3),
            meeting_at=current_datetime,
        )

        displayed_professionals = {}
        for page_number in range(1, 5):
            response = self.client.get(reverse("professionals"), {"page": page_number})
            displayed_professionals.update(
                {
                    professional.name: professional
                    for professional in response.context["professionals"]
                }
            )
        self.assertTrue(displayed_professionals[never_invited.name].invite)
        self.assertTrue(displayed_professionals[overdue_invite.name].invite)
        self.assertTrue(displayed_professionals[current_connect.name].invite)
        self.assertFalse(displayed_professionals[future_connect.name].invite)
        self.assertTrue(never_invited.invite)
        self.assertNotIn(
            "invite",
            [field.name for field in Professional._meta.get_fields()],
        )

    def test_professionals_page_sorts_by_invite_and_due_dates(self) -> None:
        """Verifies the expected behavior."""
        current_date = timezone.localdate()
        current_datetime = timezone.now()
        first = Professional.objects.create(
            name="Alpha",
            wait=timedelta(days=10),
        )
        second = Professional.objects.create(
            name="Beta",
            wait=timedelta(days=10),
        )
        third = Professional.objects.create(
            name="Charlie",
            wait=timedelta(days=11),
        )
        fourth = Professional.objects.create(
            name="Delta",
            wait=timedelta(days=11),
        )
        last = Professional.objects.create(
            name="Future Connect",
            wait=timedelta(days=30),
        )

        ProfessionalConnect.objects.create(
            professional=first,
            invite_date=current_date - timedelta(days=40),
            meeting_at=current_datetime - timedelta(days=11),
        )
        ProfessionalConnect.objects.create(
            professional=second,
            invite_date=current_date - timedelta(days=35),
            meeting_at=current_datetime - timedelta(days=11),
        )
        for professional in (third, fourth):
            ProfessionalConnect.objects.create(
                professional=professional,
                invite_date=current_date - timedelta(days=35),
                meeting_at=current_datetime - timedelta(days=12),
            )
        ProfessionalConnect.objects.create(
            professional=last,
            invite_date=current_date - timedelta(days=3),
            meeting_at=current_datetime,
        )

        response = self.client.get(reverse("professionals"))

        self.assertEqual(
            [professional.name for professional in response.context["professionals"]],
            ["Alpha"],
        )

        second_page_response = self.client.get(reverse("professionals"), {"page": 2})

        self.assertEqual(
            [professional.name for professional in second_page_response.context["professionals"]],
            ["Charlie"],
        )
        self.assertContains(second_page_response, "Professional 2 of 5")
        self.assertContains(
            second_page_response,
            'display: flex; justify-content: center; align-items: center; gap: 1rem;',
            html=False,
        )
        self.assertContains(
            second_page_response,
            'aria-label="Previous professional"',
            html=False,
        )
        self.assertContains(
            second_page_response,
            'aria-label="Next professional"',
            html=False,
        )
        self.assertContains(second_page_response, "&larr;", html=False)
        self.assertContains(second_page_response, "&rarr;", html=False)

    def test_professionals_invite_creates_connect_and_shows_message(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")

        invite_response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "invite_professional": str(professional.pk),
            },
        )

        self.assertRedirects(
            invite_response,
            f"{reverse('professionals')}?page=1&invited_professional={professional.pk}",
        )
        connect = ProfessionalConnect.objects.get(professional=professional)
        self.assertEqual(connect.description, "Ian x Ada Lovelace")
        self.assertEqual(connect.invite_date, timezone.localdate())

        response = self.client.get(
            reverse("professionals"),
            {"invited_professional": professional.pk},
        )

        self.assertContains(response, 'id="professional-invite-modal"', html=False)
        self.assertContains(
            response,
            'data-copy-source="professional-invite-message"',
            html=False,
        )
        self.assertContains(response, 'id="professional-invite-message"', html=False)
        self.assertContains(response, "Hello Ada.")
        self.assertNotContains(response, "Hello Ada Lovelace.")
        self.assertContains(
            response,
            "I have a Master's in Data Science, and I am currently looking for data engineering and software engineering roles focused in Python and SQL.",
        )

    @patch("app.views.sync_professional_connect")
    def test_professionals_connection_form_prevents_overlapping_meeting(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        mountain_timezone = ZoneInfo("America/Denver")
        professional = Professional.objects.create(name="Ada Lovelace")
        ProfessionalConnect.objects.create(
            professional=professional,
            description="Existing connection",
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 15, 10, 0, tzinfo=mountain_timezone),
        )

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "add_connection": str(professional.pk),
                "new-connection-invite_date": "2026-09-15",
                "new-connection-meeting_at": "2026-09-15T09:30",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This meeting conflicts with")
        self.assertEqual(ProfessionalConnect.objects.count(), 1)
        mock_sync.assert_not_called()

    def test_professionals_pass_deletes_professional_and_logs_connection(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")

        response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "pass_professional": str(professional.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('professionals')}?page=1")
        self.assertFalse(Professional.objects.filter(pk=professional.pk).exists())
        passed_connection = ProfessionalConnect.objects.get(
            description="Passed on Ada Lovelace"
        )
        self.assertEqual(passed_connection.invite_date, timezone.localdate())
        self.assertIsNone(passed_connection.professional)

    def test_professionals_delete_existing_cards_from_edit_modal(self) -> None:
        """Verifies the expected behavior."""
        professional = Professional.objects.create(name="Ada Lovelace")

        delete_response = self.client.post(
            reverse("professionals"),
            data={
                "page": "1",
                "delete_professional": str(professional.pk),
            },
        )

        self.assertRedirects(delete_response, f"{reverse('professionals')}?page=1")
        self.assertFalse(Professional.objects.filter(pk=professional.pk).exists())


class CompanyPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_companies_page_paginates_one_company_per_page_with_arrow_navigation(self) -> None:
        """Verifies the expected behavior."""
        companies = [
            Company(name=f"Company {index:02d}") for index in range(1, 12)
        ]
        Company.objects.bulk_create(companies)

        first_page = self.client.get(reverse("companies"))
        second_page = self.client.get(reverse("companies"), {"page": 2})

        self.assertContains(first_page, "Company 01")
        self.assertEqual(first_page.context["selected_company"].name, "Company 01")
        self.assertContains(first_page, "Company 1 of 11")
        self.assertContains(
            first_page,
            '?page=2" aria-label="Next company"',
            html=False,
        )
        self.assertContains(second_page, "Company 02")
        self.assertEqual(second_page.context["selected_company"].name, "Company 02")
        self.assertContains(second_page, "Company 2 of 11")
        self.assertContains(
            second_page,
            '?page=1" aria-label="Previous company"',
            html=False,
        )

    def test_companies_page_displays_companies_and_add_modal(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(
            name="Analytical Engines",
            website="https://analytical-engines.example.com",
            linkedin_url="https://www.linkedin.com/company/analytical-engines",
            email="contact@example.com",
            phone="555-0100",
        )

        response = self.client.get(reverse("companies"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Companies")
        self.assertContains(response, 'id="open-add-company-modal"', html=False)
        self.assertContains(response, 'id="add-company-modal"', html=False)
        self.assertContains(response, company.website)
        self.assertContains(response, company.linkedin_url)
        self.assertContains(response, company.email)
        self.assertContains(response, company.phone)
        self.assertContains(response, "Job Search")
        self.assertContains(response, "Search Terms")
        self.assertContains(response, "Observation Count")
        self.assertContains(response, "Success Count")
        self.assertContains(response, "Success Probability")
        self.assertContains(response, "Yes")
        self.assertContains(response, "Job Search Paths")

    def test_companies_page_creates_company_from_modal_form(self) -> None:
        """Verifies the expected behavior."""
        active_search_term = SearchTerm.objects.create(term="Python")
        response = self.client.post(
            reverse("companies"),
            {
                "new-company-name": "New Company",
                "new-company-website": "https://new-company.example.com",
                "new-company-linkedin_url": "https://www.linkedin.com/company/new-company",
                "new-company-email": "contact@new-company.example.com",
                "new-company-phone": "555-0101",
                "new-company-description": "A new company.",
                "new-company-job_search_enabled": "on",
                "new-company-supports_job_search_terms": "on",
                "add_company": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('companies')}?page=1")
        company = Company.objects.get(name="New Company")
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term=active_search_term).exists()
        )

    def test_companies_page_edits_and_deletes_company_from_edit_modal(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(
            name="Analytical Engines",
            website="https://analytical-engines.example.com",
        )

        page_response = self.client.get(reverse("companies"))
        self.assertContains(page_response, "<th>Edit</th>", html=False)
        self.assertContains(
            page_response,
            f'data-target="edit-company-modal-{company.pk}"',
            html=False,
        )
        self.assertContains(page_response, "Edit Company")
        self.assertContains(
            page_response,
            f'name="edit-company-{company.pk}-website"',
            html=False,
        )
        self.assertContains(
            page_response,
            'autocomplete="new-password" class="autofill-blocked" data-form-type="other"',
            html=False,
        )

        save_response = self.client.post(
            reverse("companies"),
            {
                f"edit-company-{company.pk}-name": "Analytical Engines Updated",
                f"edit-company-{company.pk}-website": "https://updated.example.com",
                f"edit-company-{company.pk}-linkedin_url": "",
                f"edit-company-{company.pk}-email": "",
                f"edit-company-{company.pk}-phone": "",
                f"edit-company-{company.pk}-description": "",
                f"edit-company-{company.pk}-job_search_enabled": "",
                f"edit-company-{company.pk}-supports_job_search_terms": "",
                "save_company": company.pk,
            },
        )
        self.assertRedirects(save_response, f"{reverse('companies')}?page=1")
        company.refresh_from_db()
        self.assertEqual(company.name, "Analytical Engines Updated")
        self.assertFalse(company.job_search_enabled)
        self.assertFalse(company.supports_job_search_terms)

        delete_response = self.client.post(
            reverse("companies"),
            {"delete_company": company.pk},
        )
        self.assertRedirects(delete_response, f"{reverse('companies')}?page=1")
        self.assertFalse(Company.objects.filter(pk=company.pk).exists())

    def test_companies_page_edit_returns_to_current_page(self) -> None:
        """Verifies the expected behavior."""
        Company.objects.bulk_create(
            [Company(name=f"Company {index:02d}") for index in range(1, 3)]
        )
        company = Company.objects.get(name="Company 02")

        response = self.client.post(
            f"{reverse('companies')}?page=2",
            {
                "page": "2",
                f"edit-company-{company.pk}-name": "Company Updated",
                f"edit-company-{company.pk}-website": "",
                f"edit-company-{company.pk}-linkedin_url": "",
                f"edit-company-{company.pk}-email": "",
                f"edit-company-{company.pk}-phone": "",
                f"edit-company-{company.pk}-description": "",
                "save_company": company.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('companies')}?page=2")
        company.refresh_from_db()
        self.assertEqual(company.name, "Company Updated")

    def test_companies_page_shows_and_edits_current_company_search_paths(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(name="Alpha Company")
        other_company = Company.objects.create(name="Beta Company")
        python_term = SearchTerm.objects.create(term="Python")
        django_term = SearchTerm.objects.create(term="Django")
        lower_probability_path = SearchPath.objects.create(
            company=company,
            search_term=django_term,
        )
        higher_probability_path = SearchPath.objects.create(
            company=company,
            search_term=python_term,
        )
        other_path = SearchPath.objects.create(
            company=other_company,
            search_term=SearchTerm.objects.create(term="Other"),
        )
        job_posting = JobPosting.objects.create(
            title="Engineer",
            company_name="Example",
        )
        SearchObservation.objects.create(
            search_path=higher_probability_path,
            job_posting=job_posting,
            complete=True,
        )
        SearchObservation.objects.create(
            search_path=higher_probability_path,
            job_posting=job_posting,
            complete=True,
        )

        response = self.client.get(reverse("companies"))
        content = response.content.decode()

        self.assertContains(response, "Job Search Paths")
        self.assertContains(response, "Observation Count")
        self.assertContains(response, "Success Count")
        self.assertContains(response, "Success Probability")
        self.assertContains(
            response,
            f'data-target="edit-company-search-path-modal-{higher_probability_path.pk}"',
            html=False,
        )
        displayed_path = response.context["company_search_paths"][0]
        self.assertEqual(displayed_path.page_observation_count, 2)
        self.assertEqual(displayed_path.page_success_count, 2)
        self.assertNotContains(response, str(other_path))
        self.assertLess(content.index("Python"), content.index("Django"))

        save_response = self.client.post(
            reverse("companies"),
            {
                "page": "1",
                f"company-search-path-{lower_probability_path.pk}-id": str(
                    lower_probability_path.pk
                ),
                f"company-search-path-{lower_probability_path.pk}-url": "https://jobs.example.com",
                f"company-search-path-{lower_probability_path.pk}-active": "on",
                "save_company_search_path": str(lower_probability_path.pk),
            },
        )

        self.assertRedirects(save_response, f"{reverse('companies')}?page=1")
        lower_probability_path.refresh_from_db()
        self.assertEqual(lower_probability_path.url, "https://jobs.example.com")

    def test_company_search_form_selects_company_from_filtered_datalist(self) -> None:
        """Verifies the expected behavior."""
        first_company = Company.objects.create(name="Alpha Company")
        selected_company = Company.objects.create(name="Beta Company")

        default_response = self.client.get(reverse("companies"))
        response = self.client.get(
            reverse("companies"),
            {"company_id": selected_company.pk},
        )

        self.assertIsNone(default_response.context["searched_company"])
        self.assertContains(
            default_response,
            'id="company-search"\n            type="text"\n            list="company-search-options"\n            value=""',
            html=False,
        )
        self.assertContains(response, "Search Company")
        self.assertContains(
            response,
            'id="company-search"',
            html=False,
        )
        self.assertContains(response, 'data-dashlane-ignore="true"', html=False)
        self.assertContains(
            response,
            f'<option value="{selected_company.name} (0.50)" data-company-id="{selected_company.pk}">',
            html=False,
        )
        self.assertEqual(response.context["selected_company"], selected_company)
        self.assertNotEqual(response.context["selected_company"], first_company)


class SearchTermsPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_search_terms_page_displays_terms_alphabetically(self) -> None:
        """Verifies the expected behavior."""
        SearchTerm.objects.create(term="Python", active=False)
        SearchTerm.objects.create(term="Data Engineer")

        response = self.client.get(reverse("search_terms"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Search Terms")
        self.assertContains(response, 'id="open-add-search-term-modal"', html=False)
        self.assertContains(response, "Search Term 1 of 2")
        self.assertContains(response, "Data Engineer")
        self.assertEqual(response.context["selected_search_term"].term, "Data Engineer")
        self.assertContains(response, "Yes")
        self.assertContains(response, "Observation Count")
        self.assertContains(response, "Success Count")
        self.assertContains(response, "Success Probability")

        second_page_response = self.client.get(f"{reverse('search_terms')}?page=2")

        self.assertContains(second_page_response, "Search Term 2 of 2")
        self.assertContains(second_page_response, "Python")
        self.assertEqual(second_page_response.context["selected_search_term"].term, "Python")
        self.assertContains(second_page_response, "No")

    def test_search_search_term_form_selects_term_from_filtered_datalist(self) -> None:
        """Verifies the search form selects the requested search term."""
        first_search_term = SearchTerm.objects.create(term="Data Engineer")
        selected_search_term = SearchTerm.objects.create(term="Python")

        default_response = self.client.get(reverse("search_terms"))
        response = self.client.get(
            reverse("search_terms"),
            {"search_term_id": selected_search_term.pk},
        )

        self.assertIsNone(default_response.context["searched_search_term"])
        self.assertContains(
            default_response,
            'id="search-term-search"\n            type="text"\n            list="search-term-search-options"\n            value=""',
            html=False,
        )
        self.assertContains(response, "Search Search Term")
        self.assertContains(response, 'data-dashlane-ignore="true"', html=False)
        self.assertContains(response, 'autocomplete="new-password"', html=False)
        self.assertContains(
            response,
            f'<option value="{selected_search_term.term} (0.50)" data-search-term-id="{selected_search_term.pk}">',
            html=False,
        )
        self.assertEqual(response.context["selected_search_term"], selected_search_term)
        self.assertNotEqual(response.context["selected_search_term"], first_search_term)

    def test_search_terms_page_creates_and_edits_search_term(self) -> None:
        """Verifies the expected behavior."""
        create_response = self.client.post(
            reverse("search_terms"),
            {
                "new-search-term-term": "Python",
                "new-search-term-active": "on",
                "add_search_term": "1",
            },
        )

        self.assertRedirects(create_response, f"{reverse('search_terms')}?page=1")
        search_term = SearchTerm.objects.get(term="Python")

        edit_response = self.client.post(
            reverse("search_terms"),
            {
                f"edit-search-term-{search_term.pk}-term": "Django",
                "save_search_term": search_term.pk,
            },
        )

        self.assertRedirects(edit_response, f"{reverse('search_terms')}?page=1")
        search_term.refresh_from_db()
        self.assertEqual(search_term.term, "Django")
        self.assertFalse(search_term.active)

    def test_creating_a_term_creates_paths_for_eligible_sources(self) -> None:
        """Verifies the Search Terms page creates paths for a new term, even if inactive."""
        enabled_platform = Platform.objects.create(name="Enabled Platform")
        Platform.objects.create(name="Disabled Platform", job_search_enabled=False)
        enabled_company = Company.objects.create(name="Enabled Company")
        Company.objects.create(
            name="Company Without Terms",
            supports_job_search_terms=False,
        )
        Company.objects.create(name="Disabled Company", job_search_enabled=False)

        response = self.client.post(
            reverse("search_terms"),
            {
                "new-search-term-term": "Python",
                "add_search_term": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('search_terms')}?page=1")
        search_term = SearchTerm.objects.get(term="Python")
        self.assertFalse(search_term.active)
        self.assertTrue(
            SearchPath.objects.filter(
                platform=enabled_platform,
                company__isnull=True,
                search_term=search_term,
            ).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(
                company=enabled_company,
                platform__isnull=True,
                search_term=search_term,
            ).exists()
        )
        self.assertEqual(SearchPath.objects.filter(search_term=search_term).count(), 2)

    @patch("app.views.create_search_term_search_paths", side_effect=RuntimeError("path failure"))
    def test_creating_a_term_rolls_back_when_path_creation_fails(
        self,
        mock_create_paths: Any,
    ) -> None:
        """Verifies that a failed path creation does not leave a saved term behind."""
        with self.assertRaises(RuntimeError):
            self.client.post(
                reverse("search_terms"),
                {
                    "new-search-term-term": "Python",
                    "add_search_term": "1",
                },
            )

        self.assertFalse(SearchTerm.objects.filter(term="Python").exists())
        mock_create_paths.assert_called_once()

    def test_deleting_search_term_preserves_paths_and_observations(self) -> None:
        """Verifies the expected behavior."""
        search_term = SearchTerm.objects.create(term="Python")
        platform = Platform.objects.create(name="Example Platform")
        search_path = SearchPath.objects.create(
            platform=platform,
            search_term=search_term,
        )
        observation = SearchObservation.objects.create(search_path=search_path)

        page_response = self.client.get(reverse("search_terms"))
        self.assertContains(page_response, "Search paths and historical observations will be kept.")

        delete_response = self.client.post(
            reverse("search_terms"),
            {"delete_search_term": search_term.pk},
        )

        self.assertRedirects(delete_response, f"{reverse('search_terms')}?page=1")
        self.assertFalse(SearchTerm.objects.filter(pk=search_term.pk).exists())
        search_path.refresh_from_db()
        self.assertIsNone(search_path.search_term)
        self.assertTrue(SearchObservation.objects.filter(pk=observation.pk).exists())

    def test_search_terms_page_shows_and_edits_selected_terms_search_paths(self) -> None:
        """Verifies the expected behavior."""
        search_term = SearchTerm.objects.create(term="Python")
        other_term = SearchTerm.objects.create(term="SQL")
        higher_probability_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Alpha Platform"),
            search_term=search_term,
        )
        lower_probability_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Beta Platform"),
            search_term=search_term,
        )
        SearchPath.objects.create(
            platform=Platform.objects.create(name="Other Platform"),
            search_term=other_term,
        )
        job_posting = JobPosting.objects.create(
            title="Engineer",
            company_name="Example",
            apply_to=True,
        )
        SearchObservation.objects.create(
            search_path=higher_probability_path,
            job_posting=job_posting,
            complete=True,
        )

        response = self.client.get(reverse("search_terms"))

        self.assertEqual(response.context["selected_search_term"], search_term)
        self.assertContains(response, "Job Search Paths")
        self.assertContains(response, "Observation Count")
        self.assertContains(response, "Success Count")
        self.assertContains(response, "Success Probability")
        self.assertContains(
            response,
            f'edit-search-term-search-path-modal-{higher_probability_path.pk}',
            html=False,
        )
        self.assertNotContains(response, "Other Platform")
        self.assertEqual(
            response.context["search_term_search_paths"],
            [higher_probability_path, lower_probability_path],
        )
        displayed_path = response.context["search_term_search_paths"][0]
        self.assertEqual(displayed_path.page_observation_count, 1)
        self.assertEqual(displayed_path.page_success_count, 1)

        save_response = self.client.post(
            reverse("search_terms"),
            {
                "page": "1",
                f"search-term-search-path-{higher_probability_path.pk}-url": (
                    "https://jobs.example.com/python"
                ),
                f"search-term-search-path-{higher_probability_path.pk}-active": "on",
                "save_search_term_search_path": higher_probability_path.pk,
            },
        )

        self.assertRedirects(save_response, f"{reverse('search_terms')}?page=1")
        higher_probability_path.refresh_from_db()
        self.assertEqual(higher_probability_path.url, "https://jobs.example.com/python")


class CreateSearchPathsCommandTests(TestCase):
    def test_command_creates_only_missing_valid_search_paths_idempotently(self) -> None:
        """Verifies the expected behavior."""
        active_first = SearchTerm.objects.create(term="Django")
        active_second = SearchTerm.objects.create(term="Python")
        inactive = SearchTerm.objects.create(term="Inactive", active=False)
        disabled_company = Company.objects.create(
            name="Disabled Company",
            job_search_enabled=False,
        )
        company_without_terms = Company.objects.create(
            name="Company Without Terms",
            supports_job_search_terms=False,
        )
        company_with_terms = Company.objects.create(name="Company With Terms")
        disabled_platform = Platform.objects.create(
            name="Disabled Platform",
            job_search_enabled=False,
        )
        platform = Platform.objects.create(name="Platform")
        SearchPath.objects.create(company=company_without_terms)

        output = StringIO()
        call_command("create_search_paths", stdout=output)

        self.assertIn("SearchPaths created: 5", output.getvalue())
        self.assertIn("SearchPaths already existed: 1", output.getvalue())
        self.assertFalse(SearchPath.objects.filter(company=disabled_company).exists())
        self.assertFalse(SearchPath.objects.filter(platform=disabled_platform).exists())
        self.assertFalse(SearchPath.objects.filter(search_term=inactive).exists())
        self.assertEqual(
            SearchPath.objects.filter(company=company_without_terms).count(),
            1,
        )
        self.assertEqual(
            SearchPath.objects.filter(company=company_with_terms).count(),
            3,
        )
        self.assertEqual(SearchPath.objects.filter(platform=platform).count(), 2)
        self.assertFalse(
            SearchPath.objects.filter(platform=platform, search_term__isnull=True).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(
                company=company_with_terms,
                search_term=active_first,
            ).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(
                company=company_with_terms,
                search_term=active_second,
            ).exists()
        )

        repeated_output = StringIO()
        call_command("create_search_paths", stdout=repeated_output)

        self.assertIn("SearchPaths created: 0", repeated_output.getvalue())
        self.assertIn("SearchPaths already existed: 6", repeated_output.getvalue())


class CompanySearchPathServiceTests(TestCase):
    def test_creates_all_active_company_paths_idempotently(self) -> None:
        """Verifies the expected behavior."""
        active_first = SearchTerm.objects.create(term="Django")
        active_second = SearchTerm.objects.create(term="Python")
        inactive = SearchTerm.objects.create(term="Inactive", active=False)
        company = Company.objects.create(name="Enabled Company")

        result = create_company_search_paths(company)

        self.assertEqual(result.created, 3)
        self.assertEqual(result.existing, 0)
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term__isnull=True).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term=active_first).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term=active_second).exists()
        )
        self.assertFalse(SearchPath.objects.filter(company=company, search_term=inactive).exists())

        repeated_result = create_company_search_paths(company)

        self.assertEqual(repeated_result.created, 0)
        self.assertEqual(repeated_result.existing, 3)
        self.assertEqual(SearchPath.objects.filter(company=company).count(), 3)

    def test_creates_only_blank_path_without_terms_and_skips_disabled_companies(self) -> None:
        """Verifies the expected behavior."""
        SearchTerm.objects.create(term="Python")
        company_without_terms = Company.objects.create(
            name="Company Without Terms",
            supports_job_search_terms=False,
        )
        disabled_company = Company.objects.create(
            name="Disabled Company",
            job_search_enabled=False,
        )

        create_company_search_paths(company_without_terms)
        disabled_result = create_company_search_paths(disabled_company)

        self.assertEqual(SearchPath.objects.filter(company=company_without_terms).count(), 1)
        self.assertFalse(SearchPath.objects.filter(company=disabled_company).exists())
        self.assertEqual(disabled_result.created, 0)
        self.assertEqual(disabled_result.existing, 0)


class PlatformSearchPathServiceTests(TestCase):
    def test_creates_active_term_paths_idempotently_for_an_enabled_platform(self) -> None:
        """Verifies the expected behavior."""
        active_first = SearchTerm.objects.create(term="Django")
        active_second = SearchTerm.objects.create(term="Python")
        inactive = SearchTerm.objects.create(term="Inactive", active=False)
        platform = Platform.objects.create(name="Enabled Platform")

        result = create_platform_search_paths(platform)

        self.assertEqual(result.created, 2)
        self.assertEqual(result.existing, 0)
        self.assertTrue(
            SearchPath.objects.filter(
                platform=platform,
                company__isnull=True,
                search_term=active_first,
            ).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(
                platform=platform,
                company__isnull=True,
                search_term=active_second,
            ).exists()
        )
        self.assertFalse(
            SearchPath.objects.filter(platform=platform, search_term=inactive).exists()
        )
        self.assertFalse(
            SearchPath.objects.filter(platform=platform, search_term__isnull=True).exists()
        )

        repeated_result = create_platform_search_paths(platform)

        self.assertEqual(repeated_result.created, 0)
        self.assertEqual(repeated_result.existing, 2)
        self.assertEqual(SearchPath.objects.filter(platform=platform).count(), 2)

    def test_skips_disabled_platform(self) -> None:
        """Verifies the expected behavior."""
        SearchTerm.objects.create(term="Python")
        platform = Platform.objects.create(
            name="Disabled Platform",
            job_search_enabled=False,
        )

        result = create_platform_search_paths(platform)

        self.assertEqual(result.created, 0)
        self.assertEqual(result.existing, 0)
        self.assertFalse(SearchPath.objects.filter(platform=platform).exists())


class SearchTermSearchPathServiceTests(TestCase):
    def test_creates_eligible_source_paths_idempotently(self) -> None:
        """Verifies a term creates exactly one path for each eligible source."""
        search_term = SearchTerm.objects.create(term="Python", active=False)
        platform = Platform.objects.create(name="Enabled Platform")
        Platform.objects.create(name="Disabled Platform", job_search_enabled=False)
        company = Company.objects.create(name="Enabled Company")
        Company.objects.create(
            name="Company Without Terms",
            supports_job_search_terms=False,
        )
        Company.objects.create(name="Disabled Company", job_search_enabled=False)

        result = create_search_term_search_paths(search_term)

        self.assertEqual(result.created, 2)
        self.assertEqual(result.existing, 0)
        self.assertTrue(
            SearchPath.objects.filter(
                platform=platform,
                company__isnull=True,
                search_term=search_term,
            ).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(
                company=company,
                platform__isnull=True,
                search_term=search_term,
            ).exists()
        )

        repeated_result = create_search_term_search_paths(search_term)

        self.assertEqual(repeated_result.created, 0)
        self.assertEqual(repeated_result.existing, 2)
        self.assertEqual(SearchPath.objects.filter(search_term=search_term).count(), 2)


class SearchObservationStatisticsTests(TestCase):
    def test_source_statistics_aggregate_completed_non_expired_observations(self) -> None:
        """Verifies source statistics aggregate paths before calculating probability."""
        platform = Platform.objects.create(name="Example Platform")
        company = Company.objects.create(name="Example Company")
        search_term = SearchTerm.objects.create(term="Python")
        platform_path = SearchPath.objects.create(platform=platform, search_term=search_term)
        company_path = SearchPath.objects.create(company=company, search_term=search_term)
        unrelated_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Other Platform"),
            search_term=SearchTerm.objects.create(term="SQL"),
        )
        successful_posting = JobPosting.objects.create(
            title="Successful Role",
            company_name="Example",
            apply_to=True,
        )
        unsuccessful_posting = JobPosting.objects.create(
            title="Unsuccessful Role",
            company_name="Example",
            apply_to=False,
        )
        expired_posting = JobPosting.objects.create(
            title="Expired Role",
            company_name="Example",
            expired=True,
        )
        SearchObservation.objects.create(
            search_path=platform_path,
            job_posting=successful_posting,
            complete=True,
        )
        SearchObservation.objects.create(
            search_path=platform_path,
            job_posting=unsuccessful_posting,
            complete=True,
        )
        SearchObservation.objects.create(
            search_path=platform_path,
            job_posting=expired_posting,
            complete=True,
        )
        SearchObservation.objects.create(search_path=platform_path, complete=False)
        SearchObservation.objects.create(
            search_path=company_path,
            job_posting=successful_posting,
            complete=True,
        )
        SearchObservation.objects.create(
            search_path=unrelated_path,
            job_posting=successful_posting,
            complete=True,
        )

        self.assertEqual(platform.observation_count, 2)
        self.assertEqual(platform.success_count, 1)
        self.assertEqual(platform.success_probability, 0.5)
        self.assertEqual(company.observation_count, 1)
        self.assertEqual(company.success_count, 1)
        self.assertEqual(company.success_probability, 2 / 3)
        self.assertEqual(search_term.observation_count, 3)
        self.assertEqual(search_term.success_count, 2)
        self.assertEqual(search_term.success_probability, 3 / 5)
        self.assertEqual(platform_path.observation_count, 2)
        self.assertEqual(platform_path.success_count, 1)
        self.assertEqual(platform_path.success_probability, 0.5)

    def test_source_statistics_use_laplace_smoothing_without_observations(self) -> None:
        """Verifies empty sources use the same smoothed probability as SearchPaths."""
        platform = Platform.objects.create(name="Empty Platform")
        company = Company.objects.create(name="Empty Company")
        search_term = SearchTerm.objects.create(term="Empty Term")

        for source in (platform, company, search_term):
            self.assertEqual(source.observation_count, 0)
            self.assertEqual(source.success_count, 0)
            self.assertEqual(source.success_probability, 0.5)


class SourcePageSuccessProbabilityOrderingTests(TestCase):
    def setUp(self) -> None:
        """Signs in as the Career administrator for source management pages."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_source_pages_sort_by_success_probability_descending(self) -> None:
        """Verifies Platform, Company, and Search Term pages prioritize higher probability."""
        platform_low = Platform.objects.create(name="Alpha Platform")
        platform_high = Platform.objects.create(name="Beta Platform")
        company_low = Company.objects.create(name="Alpha Company")
        company_high = Company.objects.create(name="Beta Company")
        term_low = SearchTerm.objects.create(term="Django")
        term_high = SearchTerm.objects.create(term="Python")
        successful_posting = JobPosting.objects.create(
            title="Successful Role",
            company_name="Example",
            apply_to=True,
        )
        for search_path in (
            SearchPath.objects.create(platform=platform_high, search_term=term_high),
            SearchPath.objects.create(company=company_high, search_term=term_high),
        ):
            SearchObservation.objects.create(
                search_path=search_path,
                job_posting=successful_posting,
                complete=True,
            )
        SearchPath.objects.create(platform=platform_low, search_term=term_low)
        SearchPath.objects.create(company=company_low, search_term=term_low)

        platforms_response = self.client.get(reverse("platforms"))
        companies_response = self.client.get(reverse("companies"))
        search_terms_response = self.client.get(reverse("search_terms"))

        self.assertEqual(platforms_response.context["selected_platform"], platform_high)
        self.assertEqual(companies_response.context["selected_company"], company_high)
        self.assertEqual(search_terms_response.context["selected_search_term"], term_high)


class JobPostingsPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_job_postings_page_shows_add_posting_modal(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(reverse("job_postings"))

        self.assertContains(response, 'id="open-add-job-posting-modal"', html=False)
        self.assertContains(response, 'id="add-job-posting-modal"', html=False)
        self.assertContains(response, "Add Posting")
        self.assertContains(response, "Create Posting")
        self.assertContains(response, "Cancel")
        self.assertContains(response, 'name="csrfmiddlewaretoken"', html=False)
        self.assertContains(response, 'name="title"', html=False)
        self.assertContains(response, 'name="company_name"', html=False)
        self.assertContains(response, 'name="url"', html=False)
        self.assertContains(response, 'name="description"', html=False)
        for field_name in ("title", "company_name", "url", "description"):
            attrs = response.context["new_job_posting_form"].fields[field_name].widget.attrs
            self.assertEqual(attrs["autocomplete"], "new-password")
            self.assertEqual(attrs["class"], "autofill-blocked")
            self.assertEqual(attrs["data-lpignore"], "true")
            self.assertEqual(attrs["data-1p-ignore"], "true")

    def test_job_postings_can_create_a_posting_from_the_add_modal(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.post(
            reverse("job_postings"),
            {
                "action": "create_posting",
                "title": "Data Engineer",
                "company_name": "Example Co",
                "url": "https://jobs.example.com/data-engineer",
                "description": "Build reliable data systems.",
            },
            follow=True,
        )

        job_posting = JobPosting.objects.get(title="Data Engineer")
        self.assertRedirects(response, reverse("job_postings"))
        self.assertEqual(job_posting.company_name, "Example Co")
        self.assertEqual(job_posting.url, "https://jobs.example.com/data-engineer")
        self.assertEqual(job_posting.description, "Build reliable data systems.")
        self.assertIsNone(job_posting.apply_to)
        self.assertFalse(job_posting.expired)
        self.assertFalse(Application.objects.filter(job_posting=job_posting).exists())
        self.assertFalse(SearchObservation.objects.filter(job_posting=job_posting).exists())
        self.assertContains(response, "Job posting created.")

    def test_job_posting_modal_preserves_invalid_submission(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.post(
            reverse("job_postings"),
            {
                "action": "create_posting",
                "title": "",
                "company_name": "Example Co",
                "url": "not-a-url",
                "description": "Detailed job description.",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["show_add_job_posting_modal"])
        self.assertContains(
            response,
            'id="add-job-posting-modal" class="modal"',
            html=False,
        )
        self.assertContains(response, 'value="Example Co"', html=False)
        self.assertContains(response, "Detailed job description.")
        self.assertContains(response, "Enter a valid URL.")
        self.assertEqual(JobPosting.objects.count(), 0)

    def test_job_postings_are_grouped_by_apply_decision_and_application_status(self) -> None:
        """Verifies the expected behavior."""
        apply_without_application = JobPosting.objects.create(
            title="Apply Without Application",
            company_name="Company A",
            apply_to=True,
        )
        apply_in_progress = JobPosting.objects.create(
            title="Apply In Progress",
            company_name="Company B",
            apply_to=True,
            url="https://example.com/jobs/apply-newer",
            description="# Data Engineering\n\nBuild **data products** with Python.",
            ai_explanation="The Python background is a strong match.",
        )
        apply_submitted = JobPosting.objects.create(
            title="Apply Submitted",
            company_name="Company Submitted",
            apply_to=True,
        )
        stopped_application = JobPosting.objects.create(
            title="Stopped Application",
            company_name="Company Stopped",
            apply_to=True,
        )
        do_not_apply = JobPosting.objects.create(
            title="Do Not Apply",
            company_name="Company C",
            apply_to=False,
            expired=True,
        )
        undecided = JobPosting.objects.create(
            title="Undecided",
            company_name="Company D",
        )
        Application.objects.create(job_posting=apply_in_progress)
        Application.objects.create(
            job_posting=apply_submitted,
            submitted=datetime(2026, 1, 5, tzinfo=UTC),
        )
        Application.objects.create(
            job_posting=stopped_application,
            stop_reason=Application.StopReason.OTHER,
        )
        JobPosting.objects.filter(pk=apply_without_application.pk).update(
            created=datetime(2026, 1, 1, tzinfo=UTC)
        )
        JobPosting.objects.filter(pk=apply_in_progress.pk).update(
            created=datetime(2026, 1, 2, tzinfo=UTC)
        )
        JobPosting.objects.filter(pk=apply_submitted.pk).update(
            created=datetime(2026, 1, 3, tzinfo=UTC)
        )
        JobPosting.objects.filter(pk=do_not_apply.pk).update(
            created=datetime(2026, 1, 4, tzinfo=UTC)
        )
        JobPosting.objects.filter(pk=undecided.pk).update(
            created=datetime(2026, 1, 5, tzinfo=UTC)
        )

        response = self.client.get(reverse("job_postings"))

        self.assertContains(response, "Job Postings")
        self.assertContains(response, "Apply To: Not Set")
        self.assertContains(response, "Apply To: Yes — No Application")
        self.assertContains(response, "Apply To: Yes -- Application in Progress")
        self.assertContains(response, "Apply To: Yes — Application Submitted")
        self.assertContains(response, "Apply To: No")
        self.assertContains(response, "Expired: No")
        self.assertContains(response, "Expired: Yes")
        self.assertContains(response, 'id="job-posting-detail-modal"', html=False)
        self.assertContains(response, 'data-description="# Data Engineering', html=False)
        self.assertContains(response, "const renderMarkdown = markdown", html=False)
        self.assertContains(response, 'id="job-posting-see-posting"', html=False)
        self.assertContains(response, 'id="job-posting-ai-explanation-panel"', html=False)
        self.assertContains(response, "Mark Expired")
        self.assertContains(response, 'id="job-posting-edit-button"', html=False)
        self.assertContains(response, 'id="job-posting-edit-panel"', html=False)
        self.assertContains(response, "Edit Posting")
        self.assertContains(response, "Delete")
        self.assertContains(response, 'id="job-posting-apply-to"', html=False)
        self.assertContains(response, 'id="job-posting-see-application"', html=False)
        self.assertContains(
            response,
            f'data-application-id="{apply_in_progress.application.pk}"',
            html=False,
        )
        self.assertNotContains(response, 'id="job-posting-ai-recommend-apply"', html=False)
        self.assertContains(response, "AI Evaluate")
        self.assertContains(response, 'class="job-posting-apply-to-field"', html=False)
        self.assertContains(response, 'detailModal.classList.add("explanation-open")', html=False)
        self.assertEqual(
            [posting.pk for posting in response.context["undecided_job_postings"]],
            [undecided.pk],
        )
        self.assertEqual(
            [
                posting.pk
                for posting in response.context["apply_without_application_job_postings"]
            ],
            [apply_without_application.pk],
        )
        self.assertEqual(
            [posting.pk for posting in response.context["apply_in_progress_job_postings"]],
            [apply_in_progress.pk],
        )
        self.assertEqual(
            [posting.pk for posting in response.context["applied_job_postings"]],
            [apply_submitted.pk],
        )
        self.assertEqual(
            [posting.pk for posting in response.context["do_not_apply_job_postings"]],
            [do_not_apply.pk],
        )
        self.assertNotContains(response, "Stopped Application")
        content = response.content.decode()
        self.assertLess(content.index("Undecided"), content.index("Apply Without Application"))
        self.assertLess(content.index("Apply Without Application"), content.index("Apply In Progress"))
        self.assertLess(content.index("Apply In Progress"), content.index("Apply Submitted"))
        self.assertLess(content.index("Apply Submitted"), content.index("Do Not Apply"))

    def test_job_postings_omits_empty_status_groups(self) -> None:
        """Shows only status sections that contain job postings."""
        JobPosting.objects.create(
            title="Undecided Role",
            company_name="Example Company",
        )

        response = self.client.get(reverse("job_postings"))

        self.assertContains(response, "Apply To: Not Set")
        self.assertEqual(response.content.decode().count('class="job-posting-group"'), 1)

    def test_job_postings_can_mark_a_posting_expired(self) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Expired Role",
            company_name="Example Co",
            apply_to=True,
        )

        response = self.client.post(
            reverse("job_postings"),
            {"job_posting_id": job_posting.pk, "action": "mark_expired"},
        )

        self.assertRedirects(response, reverse("job_postings"))
        job_posting.refresh_from_db()
        self.assertFalse(job_posting.apply_to)
        self.assertTrue(job_posting.expired)

    def test_job_postings_can_update_apply_to(self) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Undecided Role",
            company_name="Example Co",
        )

        response = self.client.post(
            reverse("job_postings"),
            {
                "job_posting_id": job_posting.pk,
                "action": "update_apply_to",
                "apply_to": "true",
            },
        )

        self.assertRedirects(response, reverse("job_postings"))
        job_posting.refresh_from_db()
        self.assertTrue(job_posting.apply_to)

    def test_job_postings_can_edit_a_posting_from_the_detail_modal(self) -> None:
        """Updates only the posting fields exposed by the edit panel."""
        job_posting = JobPosting.objects.create(
            title="Original Title",
            company_name="Original Company",
            url="https://example.com/original",
            description="Original description.",
            apply_to=True,
            ai_recommend_apply=True,
        )

        response = self.client.post(
            reverse("job_postings"),
            {
                "job_posting_id": job_posting.pk,
                "action": "update_posting",
                "edit-posting-title": "Updated Title",
                "edit-posting-company_name": "Updated Company",
                "edit-posting-url": "https://example.com/updated",
                "edit-posting-description": "Updated description.",
            },
        )

        self.assertRedirects(response, reverse("job_postings"))
        job_posting.refresh_from_db()
        self.assertEqual(job_posting.title, "Updated Title")
        self.assertEqual(job_posting.company_name, "Updated Company")
        self.assertEqual(job_posting.url, "https://example.com/updated")
        self.assertEqual(job_posting.description, "Updated description.")
        self.assertTrue(job_posting.apply_to)
        self.assertTrue(job_posting.ai_recommend_apply)

    def test_job_posting_edit_modal_preserves_invalid_submission(self) -> None:
        """Renders errors while reopening the detail and edit panels."""
        job_posting = JobPosting.objects.create(
            title="Original Title",
            company_name="Original Company",
        )

        response = self.client.post(
            reverse("job_postings"),
            {
                "job_posting_id": job_posting.pk,
                "action": "update_posting",
                "edit-posting-title": "",
                "edit-posting-company_name": "Updated Company",
                "edit-posting-url": "not-a-url",
                "edit-posting-description": "Updated description.",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["show_edit_job_posting_id"], job_posting.pk)
        self.assertContains(response, "Enter a valid URL.")
        self.assertContains(response, 'value="Updated Company"', html=False)
        self.assertEqual(JobPosting.objects.get(pk=job_posting.pk).title, "Original Title")

    def test_job_postings_can_delete_a_posting_from_the_edit_modal(self) -> None:
        """Deletes the selected posting through the edit panel."""
        job_posting = JobPosting.objects.create(
            title="Delete Me",
            company_name="Example Co",
        )

        response = self.client.post(
            reverse("job_postings"),
            {
                "job_posting_id": job_posting.pk,
                "action": "delete_posting",
            },
        )

        self.assertRedirects(response, reverse("job_postings"))
        self.assertFalse(JobPosting.objects.filter(pk=job_posting.pk).exists())

    @patch("app.views.evaluate_job_posting")
    def test_job_postings_ai_evaluation_updates_recommendation_and_decision(
        self,
        mock_evaluate: Any,
    ) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
            ai_recommend_apply=None,
            apply_to=None,
        )
        mock_evaluate.return_value = JobEvaluation(
            apply=True,
            explanation="The Python and SQL experience fits this role.",
        )

        response = self.client.post(
            reverse("job_postings"),
            {
                "job_posting_id": job_posting.pk,
                "action": "evaluate_job_posting",
            },
            follow=True,
        )

        self.assertRedirects(response, reverse("job_postings"))
        mock_evaluate.assert_called_once_with(job_posting)
        job_posting.refresh_from_db()
        self.assertTrue(job_posting.ai_recommend_apply)
        self.assertTrue(job_posting.apply_to)
        self.assertEqual(
            job_posting.ai_explanation,
            "The Python and SQL experience fits this role.",
        )
        self.assertContains(response, "AI evaluation completed.")

    def test_job_postings_can_create_an_application(self) -> None:
        """Creates at most one application for a job posting."""
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
        )

        response = self.client.post(
            reverse("job_postings"),
            {"job_posting_id": job_posting.pk, "action": "create_application"},
        )

        self.assertRedirects(response, reverse("job_postings"))
        application = Application.objects.get(job_posting=job_posting)
        self.assertEqual(application.job_posting, job_posting)

        response = self.client.post(
            reverse("job_postings"),
            {"job_posting_id": job_posting.pk, "action": "create_application"},
        )

        self.assertRedirects(response, reverse("job_postings"))
        self.assertEqual(Application.objects.filter(job_posting=job_posting).count(), 1)

    def test_job_postings_drag_drop_endpoint_updates_apply_to(self) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Undecided Role",
            company_name="Example Co",
        )

        response = self.client.post(
            reverse("update_job_posting_apply_to", args=[job_posting.pk]),
            data=json.dumps({"apply_to": True}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(response.content, {"apply_to": True})
        job_posting.refresh_from_db()
        self.assertTrue(job_posting.apply_to)

    def test_job_postings_can_unmark_an_expired_posting(self) -> None:
        """Verifies the expected behavior."""
        job_posting = JobPosting.objects.create(
            title="Expired Role",
            company_name="Example Co",
            apply_to=False,
            expired=True,
        )

        response = self.client.post(
            reverse("job_postings"),
            {"job_posting_id": job_posting.pk, "action": "unmark_expired"},
        )

        self.assertRedirects(response, reverse("job_postings"))
        job_posting.refresh_from_db()
        self.assertFalse(job_posting.expired)
        self.assertFalse(job_posting.apply_to)

class CompaniesAppliedPageTests(TestCase):
    def setUp(self) -> None:
        """Create an administrator for the private companies-applied page."""
        self.administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )

    def test_lists_submitted_application_companies_by_latest_submission(self) -> None:
        """Lists each submitted-application company once, newest first."""
        older_company = Company.objects.create(name="Older Company")
        newer_company = Company.objects.create(
            name="Newer Company",
            website="https://newer-company.example.com",
        )
        unsent_company = Company.objects.create(name="Unsent Company")
        now = timezone.localdate()

        older_application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Older role",
                company_name=older_company.name,
            ),
            company=older_company,
            submitted=now - timedelta(days=3),
        )
        Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Older company's newer role",
                company_name=older_company.name,
            ),
            company=older_company,
            submitted=now - timedelta(days=1),
        )
        Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Newer role",
                company_name=newer_company.name,
            ),
            company=newer_company,
            submitted=now,
        )
        Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Unsent role",
                company_name=unsent_company.name,
            ),
            company=unsent_company,
        )

        self.client.force_login(self.administrator)
        response = self.client.get(reverse("companies_applied"))

        companies = list(response.context["companies"])
        self.assertEqual([company.name for company in companies], [newer_company.name, older_company.name])
        self.assertEqual(companies[1].last_applied_at, older_application.submitted + timedelta(days=2))
        self.assertContains(response, "Name")
        self.assertContains(response, "Last Applied")
        self.assertContains(
            response,
            'href="https://newer-company.example.com"',
            html=False,
        )
        self.assertContains(
            response,
            'data-copy-source="companies-applied-names-copy-source"',
            html=False,
        )
        self.assertContains(
            response,
            "Newer Company: https://newer-company.example.com",
        )
        self.assertNotContains(response, unsent_company.name)

    def test_requires_career_administrator_access(self) -> None:
        """Rejects anonymous access to the private applied-companies page."""
        response = self.client.get(reverse("companies_applied"))

        self.assertEqual(response.status_code, 403)

    def test_supports_name_and_last_applied_sorting(self) -> None:
        """Applies the requested sort order using safe, supported query parameters."""
        alpha_company = Company.objects.create(name="Alpha Company")
        zulu_company = Company.objects.create(name="Zulu Company")
        now = timezone.localdate()
        for company, submitted in (
            (alpha_company, now),
            (zulu_company, now - timedelta(days=1)),
        ):
            Application.objects.create(
                job_posting=JobPosting.objects.create(
                    title=f"{company.name} role",
                    company_name=company.name,
                ),
                company=company,
                submitted=submitted,
            )

        self.client.force_login(self.administrator)
        name_desc_response = self.client.get(
            reverse("companies_applied"),
            {"sort": "name", "direction": "desc"},
        )
        last_applied_asc_response = self.client.get(
            reverse("companies_applied"),
            {"sort": "last_applied", "direction": "asc"},
        )

        self.assertEqual(
            [company.name for company in name_desc_response.context["companies"]],
            [zulu_company.name, alpha_company.name],
        )
        self.assertEqual(
            [company.name for company in last_applied_asc_response.context["companies"]],
            [zulu_company.name, alpha_company.name],
        )
        self.assertContains(name_desc_response, "?sort=name&amp;direction=asc")
        self.assertContains(last_applied_asc_response, "?sort=last_applied&amp;direction=desc")


class JobApplicationsPageTests(TestCase):
    def setUp(self) -> None:
        """Authenticates as the career administrator for private application pages."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_job_applications_are_grouped_and_sorted_by_submission_status(self) -> None:
        """Verifies the expected behavior."""
        to_apply_older = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="To Apply Older",
                company_name="Company A",
            )
        )
        to_apply_newer = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="To Apply Newer",
                company_name="Company B",
            ),
            company=Company.objects.create(name="Saved Company"),
        )
        applied_older = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Applied Older",
                company_name="Company C",
            ),
            submitted=date(2026, 1, 3),
        )
        applied_newer = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Applied Newer",
                company_name="Company D",
            ),
            submitted=date(2026, 1, 4),
        )
        accepted_application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Applied Accepted",
                company_name="Company Accepted",
            ),
            submitted=date(2026, 1, 5),
            outcome=Application.Outcome.ACCEPTED,
        )
        rejected_application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Applied Rejected",
                company_name="Company Rejected",
            ),
            submitted=date(2026, 1, 6),
            outcome=Application.Outcome.REJECTED,
        )
        stopped_older = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Stopped Older",
                company_name="Company E",
            ),
            stop_reason=Application.StopReason.OTHER,
        )
        stopped_newer = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Stopped Newer",
                company_name="Company F",
            ),
            stop_reason=Application.StopReason.APPLICATION_ISSUE,
        )
        Application.objects.filter(pk=to_apply_older.pk).update(
            created=datetime(2026, 1, 1, tzinfo=UTC)
        )
        Application.objects.filter(pk=to_apply_newer.pk).update(
            created=datetime(2026, 1, 2, tzinfo=UTC)
        )
        Application.objects.filter(pk=stopped_older.pk).update(
            created=datetime(2026, 1, 3, tzinfo=UTC)
        )
        Application.objects.filter(pk=stopped_newer.pk).update(
            created=datetime(2026, 1, 4, tzinfo=UTC)
        )
        ApplicationEmail.objects.create(
            application=applied_newer,
            gmail_message_id="applied-newer-accepted",
            sender="recruiter@example.com",
            received_at=datetime(2026, 1, 5, tzinfo=UTC),
            email_type=ApplicationEmail.EmailType.ACCEPTED,
        )

        response = self.client.get(reverse("job_applications"))

        self.assertContains(response, "Job Applications")
        self.assertContains(response, "To Apply (No Company Saved)")
        self.assertContains(response, "To Apply (Company Saved)")
        self.assertContains(response, "Applied (In Process)")
        self.assertContains(response, "Applied (Accepted)")
        self.assertContains(response, "Applied (Rejected)")
        self.assertContains(response, "Stopped")
        self.assertContains(response, "Latest email: Accepted")
        self.assertContains(response, "Latest email: No emails")
        self.assertContains(
            response,
            'class="utility-card job-application-card job-application-card-outcome-discrepancy"',
            html=False,
        )
        self.assertContains(response, "Application Issue")
        self.assertContains(
            response,
            'class="job-application-stop-reason"',
            html=False,
        )
        self.assertEqual(
            [application.pk for application in response.context["to_apply_applications"]],
            [to_apply_newer.pk, to_apply_older.pk],
        )
        self.assertEqual(
            [
                [application.pk for application in group]
                for _, group in response.context["to_apply_application_groups"]
            ],
            [[to_apply_older.pk], [to_apply_newer.pk]],
        )
        self.assertEqual(
            [application.pk for application in response.context["applied_applications"]],
            [rejected_application.pk, accepted_application.pk, applied_newer.pk, applied_older.pk],
        )
        self.assertEqual(
            [
                [application.pk for application in group]
                for _, group in response.context["applied_application_groups"]
            ],
            [
                [applied_newer.pk, applied_older.pk],
                [accepted_application.pk],
                [rejected_application.pk],
            ],
        )
        self.assertEqual(
            [application.pk for application in response.context["stopped_applications"]],
            [stopped_newer.pk, stopped_older.pk],
        )
        content = response.content.decode()
        self.assertLess(content.index("To Apply Newer"), content.index("Applied Newer"))
        self.assertLess(content.index("Applied Newer"), content.index("Applied Accepted"))
        self.assertLess(content.index("Applied Accepted"), content.index("Applied Rejected"))
        self.assertLess(content.index("Applied Rejected"), content.index("Stopped Newer"))

    def test_job_applications_omits_empty_sections(self) -> None:
        """Shows only application groups containing at least one application."""
        Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Unsubmitted Role",
                company_name="Example Company",
            )
        )

        response = self.client.get(reverse("job_applications"))

        self.assertContains(response, "To Apply (No Company Saved)")
        self.assertEqual(response.content.decode().count('class="job-application-group"'), 1)

    def test_application_details_renders_description_and_saves_company(self) -> None:
        """Moves the application company workflow from the card modal to details."""
        company = Company.objects.create(name="Example Co")
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
                description="# Role\n\nBuild **data** systems.",
            ),
            company=company,
        )

        modal_response = self.client.get(reverse("job_applications"))
        details_url = f"{reverse('application_details')}?application_id={application.pk}"
        page_response = self.client.get(details_url)

        self.assertNotContains(modal_response, 'id="application-detail-modal"', html=False)
        self.assertNotContains(modal_response, 'id="application-company-search"', html=False)
        self.assertContains(
            modal_response,
            f'href="{details_url}"',
            html=False,
        )
        self.assertContains(page_response, 'id="application-add-company-toggle"', html=False)
        self.assertContains(page_response, ">Example Co</button>", html=False)
        self.assertContains(page_response, ">Add Existing</button>", html=False)
        self.assertContains(page_response, ">Add New</button>", html=False)
        self.assertContains(
            page_response,
            'id="application-add-company-menu"',
            html=False,
        )
        self.assertContains(
            page_response,
            'class="application-company-status-button has-company"',
            html=False,
        )
        self.assertContains(
            page_response,
            '<strong>Last Applied:</strong>',
            html=False,
        )
        self.assertContains(page_response, "const addCompanyToggle", html=False)

        response = self.client.post(
            details_url,
            {
                "add_existing_company": "1",
                "company": company.pk,
            },
        )

        self.assertRedirects(response, details_url)
        application.refresh_from_db()
        self.assertEqual(application.company, company)

    def test_application_details_page_shows_application_title(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(name="Example Co")
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
                url="https://example.com/jobs/data-engineer",
                description="Build data systems.",
                ai_explanation="Strong Python match.",
            ),
            company=company,
        )

        response = self.client.get(
            reverse("application_details"),
            {"application_id": application.pk},
        )

        self.assertContains(response, "Data Engineer @ Example Co")
        self.assertContains(response, "Review Posting Details")
        self.assertContains(response, "Portfolio Information")
        self.assertContains(response, 'id="application-cover-letter-toggle"', html=False)
        self.assertContains(
            response,
            'id="application-cover-letter-content" class="hidden"',
            html=False,
        )
        self.assertContains(response, "AI Cover Letter")
        self.assertContains(
            response,
            'id="application-download-cover-letter-button"',
            html=False,
        )
        self.assertContains(response, "Save Cover Letter")
        self.assertContains(response, 'id="application-portfolio-toggle"', html=False)
        self.assertContains(
            response,
            'data-portfolio-url="/resume/?embed=1"',
            html=False,
        )
        self.assertContains(
            response,
            'data-portfolio-url="/education/?embed=1"',
            html=False,
        )
        self.assertContains(response, 'id="application-review-toggle"', html=False)
        self.assertContains(
            response,
            'id="application-review-content" class="application-review-actions hidden"',
            html=False,
        )
        self.assertContains(
            response,
            'href="https://example.com/jobs/data-engineer"',
            html=False,
        )
        self.assertContains(response, 'id="application-description-button"', html=False)
        self.assertContains(
            response,
            'id="application-ai-explanation-button"',
            html=False,
        )
        self.assertContains(response, "Build data systems.")
        self.assertContains(response, "Strong Python match.")
        self.assertContains(response, "const renderMarkdown = markdown", html=False)

    @patch("app.views.generate_cover_letter", return_value="Generated cover letter.")
    def test_application_details_generates_and_saves_cover_letter(self, mock_generate: Any) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            ),
            cover_letter="Existing draft.",
        )

        response = self.client.post(
            reverse("generate_application_cover_letter", args=[application.pk]),
            follow=True,
        )

        expected_url = f"{reverse('application_details')}?application_id={application.pk}"
        self.assertRedirects(response, expected_url)
        mock_generate.assert_called_once_with(application)
        application.refresh_from_db()
        self.assertEqual(application.cover_letter, "Generated cover letter.")
        self.assertContains(response, "AI cover letter generated.")
        self.assertContains(
            response,
            'form="application-cover-letter-form"',
            html=False,
        )

    @patch("app.views.generate_cover_letter")
    def test_cover_letter_generation_failure_preserves_existing_draft(self, mock_generate: Any) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            ),
            cover_letter="Existing draft.",
        )
        mock_generate.side_effect = CoverLetterParseError("No cover letter returned.")

        response = self.client.post(
            reverse("generate_application_cover_letter", args=[application.pk]),
            follow=True,
        )

        application.refresh_from_db()
        self.assertEqual(application.cover_letter, "Existing draft.")
        self.assertContains(response, "AI cover letter generation failed")

    def test_application_details_can_save_a_manual_cover_letter_edit(self) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            )
        )
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        response = self.client.post(
            details_url,
            {
                "save_cover_letter": "1",
                "cover_letter": "Edited cover letter.",
            },
        )

        self.assertRedirects(response, details_url)
        application.refresh_from_db()
        self.assertEqual(application.cover_letter, "Edited cover letter.")

    @patch(
        "app.services.cover_letter_pdf.timezone.localdate",
        return_value=date(2026, 10, 7),
    )
    def test_cover_letter_download_returns_a_pdf(self, mock_localdate: Any) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co.",
            ),
            cover_letter="Dear Hiring Manager,\n\nI build Python data systems.",
        )

        response = self.client.get(
            reverse("download_application_cover_letter", args=[application.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="26.10.07 Data Engineer @ Example Co Cover Letter.pdf"',
        )
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_cover_letter_download_requires_saved_body(self) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co.",
            )
        )
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        response = self.client.get(
            reverse("download_application_cover_letter", args=[application.pk]),
            follow=True,
        )

        self.assertRedirects(response, details_url)
        self.assertContains(response, "Generate or save a cover letter before downloading it.")

    def test_portfolio_embed_pages_hide_the_navigation(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(f"{reverse('resume')}?embed=1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertNotContains(response, 'class="sidebar"', html=False)

    def test_application_details_can_set_and_edit_submitted_date(self) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            )
        )
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        page_response = self.client.get(details_url)

        self.assertContains(page_response, 'id="application-submit-button"', html=False)
        self.assertContains(page_response, "Submit Application")
        self.assertContains(
            page_response,
            'id="application-submitted-date"',
            html=False,
        )
        self.assertContains(page_response, 'data-lpignore="true"', html=False)
        self.assertEqual(
            page_response.context["submitted_form"].initial["submitted_date"],
            timezone.localdate(),
        )

        response = self.client.post(
            details_url,
            {
                "save_submitted": "1",
                "submitted_date": "2026-10-04",
            },
        )

        self.assertRedirects(response, details_url)
        application.refresh_from_db()
        self.assertEqual(application.submitted, date(2026, 10, 4))
        self.assertNotIsInstance(application.submitted, datetime)
        submitted_response = self.client.get(details_url)
        self.assertContains(submitted_response, "Submitted")

        clear_response = self.client.post(
            details_url,
            {
                "save_submitted": "1",
                "submitted_date": "",
            },
        )

        self.assertRedirects(clear_response, details_url)
        application.refresh_from_db()
        self.assertIsNone(application.submitted)

    def test_application_details_shows_company_last_applied_in_days(self) -> None:
        """Shows company application recency on the details page."""
        company = Company.objects.create(name="Applied Company")
        Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Earlier Application",
                company_name="Applied Company",
            ),
            company=company,
            submitted=timezone.now() - timedelta(days=5),
        )

        current_application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Current Application",
                company_name="Applied Company",
            ),
            company=company,
        )
        response = self.client.get(
            reverse("application_details"),
            {"application_id": current_application.pk},
        )

        self.assertContains(
            response,
            "Last Applied:</strong>",
            html=False,
        )
        self.assertContains(response, "5 days")
        self.assertContains(
            response,
            "application-last-applied-recent",
            html=False,
        )

    def test_application_details_can_create_and_attach_a_new_company(self) -> None:
        """Creates and attaches a company from Application Details."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Software Engineer",
                company_name="New Company",
            )
        )

        details_url = f"{reverse('application_details')}?application_id={application.pk}"
        page_response = self.client.get(details_url)

        self.assertContains(page_response, ">Add New</button>", html=False)
        self.assertContains(
            page_response,
            'id="application-new-company-modal"',
            html=False,
        )
        self.assertContains(page_response, "Add New Company")

        response = self.client.post(
            details_url,
            {
                "add_new_company": "1",
                "new-company-name": "New Company",
            },
        )

        self.assertRedirects(response, details_url)
        application.refresh_from_db()
        self.assertEqual(application.company.name, "New Company")

    def test_application_details_saves_stop_reason(self) -> None:
        """Saves the stop reason from the Application Details modal."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Software Engineer",
                company_name="Example Co",
            )
        )
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        page_response = self.client.get(details_url)

        self.assertContains(page_response, 'id="application-stop-reason-button"', html=False)
        self.assertContains(page_response, "Stop?")
        self.assertContains(page_response, 'id="application-stop-reason-modal"', html=False)

        response = self.client.post(
            details_url,
            {
                "save_stop_reason": "1",
                "stop_reason": Application.StopReason.NO_LONGER_INTERESTED,
            },
        )

        self.assertRedirects(response, details_url)
        application.refresh_from_db()
        self.assertEqual(
            application.stop_reason,
            Application.StopReason.NO_LONGER_INTERESTED,
        )


class ApplicationEmailModelTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            )
        )

    def test_my_response_forces_outgoing_on_create_and_update_fields_save(self) -> None:
        """Verifies the expected behavior."""
        application_email = ApplicationEmail.objects.create(
            application=self.application,
            gmail_message_id="message-1",
            sender="ian@example.com",
            received_at=datetime(2026, 10, 7, tzinfo=UTC),
            email_type=ApplicationEmail.EmailType.MY_RESPONSE,
            direction=ApplicationEmail.Direction.INCOMING,
        )

        self.assertEqual(application_email.direction, ApplicationEmail.Direction.OUTGOING)

        application_email.direction = ApplicationEmail.Direction.INCOMING
        application_email.save(update_fields=["email_type"])
        application_email.refresh_from_db()

        self.assertEqual(application_email.direction, ApplicationEmail.Direction.OUTGOING)

    def test_reclassifying_from_my_response_preserves_existing_direction(self) -> None:
        """Verifies the expected behavior."""
        application_email = ApplicationEmail.objects.create(
            application=self.application,
            gmail_message_id="message-1",
            sender="ian@example.com",
            received_at=datetime(2026, 10, 7, tzinfo=UTC),
            email_type=ApplicationEmail.EmailType.MY_RESPONSE,
        )

        application_email.email_type = ApplicationEmail.EmailType.INTERVIEW
        application_email.save(update_fields=["email_type"])
        application_email.refresh_from_db()

        self.assertEqual(application_email.direction, ApplicationEmail.Direction.OUTGOING)

    def test_latest_email_type_and_outcome_discrepancy(self) -> None:
        """Uses the newest email and highlights only outcome mismatches."""
        self.assertIsNone(self.application.last_email_type)
        self.assertEqual(self.application.last_email_type_display, "No emails")
        self.assertFalse(self.application.has_email_outcome_discrepancy)

        received_at = datetime(2026, 10, 7, tzinfo=UTC)
        ApplicationEmail.objects.create(
            application=self.application,
            gmail_message_id="rejected-email",
            sender="recruiter@example.com",
            received_at=received_at,
            email_type=ApplicationEmail.EmailType.REJECTED,
        )
        ApplicationEmail.objects.create(
            application=self.application,
            gmail_message_id="accepted-email",
            sender="recruiter@example.com",
            received_at=received_at,
            email_type=ApplicationEmail.EmailType.ACCEPTED,
        )

        self.assertEqual(
            self.application.last_email_type,
            ApplicationEmail.EmailType.ACCEPTED,
        )
        self.assertEqual(self.application.last_email_type_display, "Accepted")
        self.assertTrue(self.application.has_email_outcome_discrepancy)

        self.application.outcome = Application.Outcome.ACCEPTED
        self.application.save(update_fields=["outcome"])

        self.assertFalse(self.application.has_email_outcome_discrepancy)


class SearchObservationSuccessTests(TestCase):
    def create_observation(self, *, complete: Any=True, job_posting: Any=None) -> Any:
        """Executes this callable."""
        return SearchObservation.objects.create(
            complete=complete,
            job_posting=job_posting,
        )

    def create_application(self, **application_fields: Any) -> Any:
        """Executes this callable."""
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
            apply_to=True,
        )
        return Application.objects.create(job_posting=job_posting, **application_fields)

    def test_existing_observation_success_rules_are_preserved(self) -> None:
        """Verifies the expected behavior."""
        self.assertIsNone(self.create_observation(complete=False).success)
        self.assertFalse(self.create_observation().success)

        expired_posting = JobPosting.objects.create(
            title="Expired",
            company_name="Example Co",
            expired=True,
        )
        self.assertIsNone(self.create_observation(job_posting=expired_posting).success)

        declined_posting = JobPosting.objects.create(
            title="Declined",
            company_name="Example Co",
            apply_to=False,
        )
        self.assertFalse(self.create_observation(job_posting=declined_posting).success)

        applied_posting = JobPosting.objects.create(
            title="Applied",
            company_name="Example Co",
            apply_to=True,
        )
        self.assertTrue(self.create_observation(job_posting=applied_posting).success)

    def test_stopped_application_is_unsuccessful_regardless_of_outcome_and_stage(self) -> None:
        """Verifies the expected behavior."""
        application = self.create_application(
            stop_reason=Application.StopReason.OTHER,
            outcome=Application.Outcome.ACCEPTED,
            stage=Application.Stage.INTERVIEWED,
        )

        self.assertFalse(self.create_observation(job_posting=application.job_posting).success)

    def test_application_success_uses_outcome_and_highest_stage(self) -> None:
        """Verifies the expected behavior."""
        for outcome in Application.Outcome:
            for stage in Application.Stage:
                with self.subTest(outcome=outcome, stage=stage):
                    application = self.create_application(outcome=outcome, stage=stage)
                    observation = self.create_observation(job_posting=application.job_posting)
                    expected = (
                        True
                        if outcome in {
                            Application.Outcome.IN_PROCESS,
                            Application.Outcome.ACCEPTED,
                        }
                        else stage in {
                            Application.Stage.ASSESSED,
                            Application.Stage.INTERVIEWED,
                        }
                    )
                    self.assertEqual(observation.success, expected)

    def test_application_defaults_and_stage_are_not_automatically_decreased_on_rejection(self) -> None:
        """Verifies the expected behavior."""
        application = self.create_application()
        self.assertEqual(application.outcome, Application.Outcome.IN_PROCESS)
        self.assertEqual(application.stage, Application.Stage.SUBMITTED)

        application.stage = Application.Stage.INTERVIEWED
        application.outcome = Application.Outcome.REJECTED
        application.save(update_fields=["stage", "outcome"])
        application.refresh_from_db()

        self.assertEqual(application.stage, Application.Stage.INTERVIEWED)
        self.assertEqual(application.outcome, Application.Outcome.REJECTED)


class ApplicationProgressTests(TestCase):
    def test_application_details_saves_outcome_and_stage(self) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
            )
        )
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        response = self.client.post(
            details_url,
            {
                "save_application_progress": "1",
                "outcome": Application.Outcome.REJECTED,
                "stage": Application.Stage.INTERVIEWED,
            },
        )

        self.assertRedirects(response, details_url)
        application.refresh_from_db()
        self.assertEqual(application.outcome, Application.Outcome.REJECTED)
        self.assertEqual(application.stage, Application.Stage.INTERVIEWED)

        page_response = self.client.get(details_url)
        self.assertContains(page_response, "Application Progress")
        self.assertContains(page_response, "Rejected")
        self.assertContains(page_response, "Interviewed")

    def test_job_search_statistics_reflect_outcome_and_stage_changes(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(name="Example Co")
        search_path = SearchPath.objects.create(company=company)
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Data Engineer",
                company_name="Example Co",
                apply_to=True,
            )
        )
        SearchObservation.objects.create(
            search_path=search_path,
            job_posting=application.job_posting,
            complete=True,
        )

        def success_count() -> Any:
            """Executes this callable."""
            response = self.client.get(reverse("job_search"))
            displayed_path = next(
                path
                for path in response.context["search_path_options"]
                if path.pk == search_path.pk
            )
            return displayed_path.page_success_count

        self.assertEqual(success_count(), 1)

        application.outcome = Application.Outcome.REJECTED
        application.stage = Application.Stage.SUBMITTED
        application.save(update_fields=["outcome", "stage"])
        self.assertEqual(success_count(), 0)

        application.stage = Application.Stage.ASSESSED
        application.save(update_fields=["stage"])
        self.assertEqual(success_count(), 1)


class EmailsPageTests(TestCase):
    def setUp(self) -> None:
        """Signs in as the Career administrator for private email workflows."""
        self.administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(self.administrator)

    @patch("app.views.get_email")
    @patch("app.views.search_emails")
    def test_emails_page_lists_inbox_messages_without_saving_them(
        self,
        mock_search_emails: Any,
        mock_get_email: Any,
    ) -> None:
        """Verifies the expected behavior."""
        mock_search_emails.return_value = {
            "messages": [
                {"message_id": "message-new", "thread_id": "thread-new"},
                {"message_id": "message-old", "thread_id": "thread-old"},
            ],
            "next_page_token": "next-page",
        }
        mock_get_email.side_effect = [
            {
                "message_id": "message-new",
                "sender": "Recruiter <jobs@example.com>",
                "subject": "New role",
                "plain_text_body": "This is a recent opportunity.",
                "html_body": "<p>This is a <strong>recent</strong> opportunity.</p>",
                "received_at": datetime(2026, 10, 2, 10, 0, tzinfo=UTC),
            },
            {
                "message_id": "message-old",
                "sender": "jobs@example.com",
                "subject": "Older role",
                "plain_text_body": "This is an older opportunity.",
                "received_at": datetime(2026, 10, 1, 10, 0, tzinfo=UTC),
            },
        ]

        response = self.client.get(reverse("emails"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recruiter")
        self.assertContains(response, "&lt;jobs@example.com&gt;", html=False)
        self.assertContains(response, "New role")
        self.assertContains(response, "Load More Messages")
        self.assertContains(response, 'id="email-assignment-panel"', html=False)
        self.assertContains(response, 'id="email-preview-modal"', html=False)
        self.assertContains(response, 'id="email-preview-modal-html"', html=False)
        self.assertContains(response, 'class="email-preview-button"', html=False)
        self.assertContains(response, 'createFilter("Search application", "Job title")', html=False)
        self.assertContains(response, 'createFilter("Search company", "Company name")', html=False)
        self.assertContains(response, 'applicationFilter.addEventListener("input", filterApplications)', html=False)
        self.assertContains(response, 'companyFilter.addEventListener("input", filterApplications)', html=False)
        self.assertContains(
            response,
            'data-html-body="&lt;p&gt;This is a &lt;strong&gt;recent&lt;/strong&gt; opportunity.&lt;/p&gt;"',
            html=False,
        )
        self.assertContains(response, "previewModalHtml.srcdoc = button.dataset.htmlBody;", html=False)
        self.assertFalse(ApplicationEmail.objects.exists())
        mock_search_emails.assert_called_once_with(
            query="in:inbox",
            max_results=20,
            page_token=None,
        )

    @patch("app.views.get_email")
    def test_email_options_prioritize_applications_with_matching_sender(self, mock_get_email: Any) -> None:
        """Verifies the expected behavior."""
        older_match = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Older Match", company_name="A")
        )
        newer_match = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Newer Match", company_name="B")
        )
        newest_other = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Newest Other", company_name="C")
        )
        Application.objects.filter(pk=older_match.pk).update(
            created=datetime(2026, 10, 1, tzinfo=UTC)
        )
        Application.objects.filter(pk=newer_match.pk).update(
            created=datetime(2026, 10, 2, tzinfo=UTC)
        )
        Application.objects.filter(pk=newest_other.pk).update(
            created=datetime(2026, 10, 3, tzinfo=UTC)
        )
        ApplicationEmail.objects.create(
            application=older_match,
            gmail_message_id="existing-older",
            sender="recruiting@example.com",
            received_at=datetime(2026, 9, 1, tzinfo=UTC),
        )
        ApplicationEmail.objects.create(
            application=newer_match,
            gmail_message_id="existing-newer",
            sender="RECRUITING@example.com",
            received_at=datetime(2026, 9, 2, tzinfo=UTC),
        )
        mock_get_email.return_value = {
            "message_id": "message-1",
            "sender": "Recruiting Team <recruiting@example.com>",
        }

        response = self.client.get(
            reverse("email_application_options", args=["message-1"])
        )

        self.assertEqual(response.status_code, 200)
        applications = response.json()["applications"]
        self.assertEqual(
            [application["id"] for application in applications],
            [newer_match.pk, older_match.pk, newest_other.pk],
        )
        self.assertTrue(applications[0]["sender_match"])
        self.assertTrue(applications[1]["sender_match"])
        self.assertFalse(applications[2]["sender_match"])

    @patch("app.views.apply_labels_and_archive")
    @patch("app.views.get_or_create_label", side_effect=["company-label", "type-label"])
    @patch("app.views.get_email")
    def test_assigning_email_saves_it_labels_it_and_archives_it(
        self,
        mock_get_email: Any,
        mock_get_or_create_label: Any,
        mock_apply_labels_and_archive: Any,
    ) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(name="Example Co")
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co"),
            company=company,
        )
        received_at = datetime(2026, 10, 2, 10, 0, tzinfo=UTC)
        mock_get_email.return_value = {
            "message_id": "message-1",
            "thread_id": "thread-1",
            "subject": "Application received",
            "sender": "Recruiting Team <Recruiting@Example.com>",
            "recipients": "ian@example.com",
            "received_at": received_at,
            "plain_text_body": "Thank you for applying.",
            "html_body": "<p>Thank you for <strong>applying</strong>.</p>",
        }

        response = self.client.post(
            reverse("emails"),
            {
                "action": "assign_email",
                "gmail_message_id": "message-1",
                "application_id": application.pk,
                "email_type": ApplicationEmail.EmailType.CONFIRMATION,
            },
        )

        self.assertRedirects(response, reverse("emails"))
        self.assertNotIn("token=None", response["Location"])
        assigned_email = ApplicationEmail.objects.get(gmail_message_id="message-1")
        self.assertEqual(assigned_email.application, application)
        self.assertEqual(assigned_email.gmail_thread_id, "thread-1")
        self.assertEqual(assigned_email.sender, "recruiting@example.com")
        self.assertEqual(assigned_email.recipients, "ian@example.com")
        self.assertEqual(assigned_email.received_at, received_at)
        self.assertEqual(assigned_email.body, "Thank you for applying.")
        self.assertEqual(
            assigned_email.html_body,
            "<p>Thank you for <strong>applying</strong>.</p>",
        )
        mock_get_or_create_label.assert_has_calls(
            [
                call("Career/Companies/Example Co"),
                call("Career/Types/Application Confirmation"),
            ]
        )
        mock_apply_labels_and_archive.assert_called_once_with(
            "message-1",
            ["company-label", "type-label"],
        )

    @patch("app.views.apply_labels_and_archive")
    @patch("app.views.get_or_create_label", return_value="type-label")
    @patch("app.views.get_email")
    def test_assigning_email_preserves_a_valid_pagination_token(
        self,
        mock_get_email: Any,
        mock_get_or_create_label: Any,
        mock_apply_labels_and_archive: Any,
    ) -> None:
        """Keeps the active Gmail page when assigning an email from that page."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        mock_get_email.return_value = {
            "message_id": "message-with-token",
            "sender": "recruiter@example.com",
            "received_at": datetime(2026, 10, 2, 10, 0, tzinfo=UTC),
        }

        response = self.client.post(
            reverse("emails"),
            {
                "action": "assign_email",
                "gmail_message_id": "message-with-token",
                "application_id": application.pk,
                "email_type": ApplicationEmail.EmailType.OTHER,
                "page_token": "valid-next-page-token",
            },
        )

        self.assertRedirects(
            response,
            f"{reverse('emails')}?page_token=valid-next-page-token",
        )
        mock_get_or_create_label.assert_called_once_with("Career/Types/Other")
        mock_apply_labels_and_archive.assert_called_once_with(
            "message-with-token",
            ["type-label"],
        )

    @patch("app.views.apply_labels_and_archive")
    @patch("app.views.get_or_create_label", return_value="type-label")
    @patch("app.views.get_email")
    def test_assigning_email_discards_literal_none_pagination_token(
        self,
        mock_get_email: Any,
        mock_get_or_create_label: Any,
        mock_apply_labels_and_archive: Any,
    ) -> None:
        """Prevents a template placeholder from becoming a Gmail page token."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        mock_get_email.return_value = {
            "message_id": "message-without-token",
            "sender": "recruiter@example.com",
            "received_at": datetime(2026, 10, 2, 10, 0, tzinfo=UTC),
        }

        response = self.client.post(
            reverse("emails"),
            {
                "action": "assign_email",
                "gmail_message_id": "message-without-token",
                "application_id": application.pk,
                "email_type": ApplicationEmail.EmailType.OTHER,
                "page_token": "None",
            },
        )

        self.assertRedirects(response, reverse("emails"))
        self.assertNotIn("token=None", response["Location"])
        mock_get_or_create_label.assert_called_once_with("Career/Types/Other")
        mock_apply_labels_and_archive.assert_called_once_with(
            "message-without-token",
            ["type-label"],
        )

    @patch("app.views.apply_labels_and_archive", side_effect=GmailError("Gmail unavailable"))
    @patch("app.views.get_or_create_label", side_effect=["company-label", "type-label"])
    @patch("app.views.get_email")
    def test_assignment_is_preserved_when_gmail_labeling_and_archiving_fails(
        self,
        mock_get_email: Any,
        mock_get_or_create_label: Any,
        mock_apply_labels_and_archive: Any,
    ) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(name="Example Co")
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co"),
            company=company,
        )
        mock_get_email.return_value = {
            "message_id": "message-1",
            "sender": "recruiting@example.com",
            "received_at": datetime(2026, 10, 2, 10, 0, tzinfo=UTC),
        }

        response = self.client.post(
            reverse("emails"),
            {
                "action": "assign_email",
                "gmail_message_id": "message-1",
                "application_id": application.pk,
                "email_type": ApplicationEmail.EmailType.OTHER,
            },
            follow=True,
        )

        self.assertTrue(ApplicationEmail.objects.filter(gmail_message_id="message-1").exists())
        self.assertContains(response, "could not be archived")
        mock_apply_labels_and_archive.assert_called_once_with(
            "message-1",
            ["company-label", "type-label"],
        )

    @patch("app.views.get_email")
    def test_assigning_existing_gmail_message_does_not_create_a_duplicate(self, mock_get_email: Any) -> None:
        """Verifies the expected behavior."""
        original_application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Original", company_name="A")
        )
        other_application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Other", company_name="B")
        )
        ApplicationEmail.objects.create(
            application=original_application,
            gmail_message_id="message-1",
            sender="recruiter@example.com",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        mock_get_email.return_value = {
            "message_id": "message-1",
            "sender": "recruiter@example.com",
            "received_at": datetime(2026, 10, 1, tzinfo=UTC),
        }

        response = self.client.post(
            reverse("emails"),
            {
                "action": "assign_email",
                "gmail_message_id": "message-1",
                "application_id": other_application.pk,
                "email_type": ApplicationEmail.EmailType.OTHER,
            },
        )

        self.assertRedirects(response, reverse("emails"))
        self.assertEqual(ApplicationEmail.objects.filter(gmail_message_id="message-1").count(), 1)
        assigned_email = ApplicationEmail.objects.get(gmail_message_id="message-1")
        self.assertEqual(assigned_email.application, original_application)

    def test_undoing_an_email_assignment_deletes_only_that_application_email(self) -> None:
        """Verifies that undo removes the selected local email assignment."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        assigned_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="message-1",
            sender="recruiter@example.com",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        other_assigned_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="message-2",
            sender="other@example.com",
            received_at=datetime(2026, 10, 2, tzinfo=UTC),
        )

        response = self.client.post(
            reverse("emails"),
            {
                "action": "undo_email_assignment",
                "gmail_message_id": assigned_email.gmail_message_id,
                "page_token": "next-page",
            },
        )

        self.assertRedirects(response, f"{reverse('emails')}?page_token=next-page")
        self.assertFalse(ApplicationEmail.objects.filter(pk=assigned_email.pk).exists())
        self.assertTrue(ApplicationEmail.objects.filter(pk=other_assigned_email.pk).exists())

    @patch("app.views.get_email")
    def test_email_options_include_assigned_application_for_undo_action(
        self,
        mock_get_email: Any,
    ) -> None:
        """Verifies that assigned messages can be identified by the side panel."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="message-1",
            sender="recruiter@example.com",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )

        response = self.client.get(reverse("email_application_options", args=["message-1"]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["assigned_application"]["id"], application.pk)
        mock_get_email.assert_not_called()

    def test_application_details_groups_emails_by_thread_and_orders_them(self) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        older_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="older",
            gmail_thread_id="thread-1",
            sender="old@example.com",
            subject="Older email",
            body="Older saved body",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        newer_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="newer",
            gmail_thread_id="thread-1",
            sender="new@example.com",
            subject="Newer email",
            body="Newer saved body",
            html_body="<p>Newer <strong>saved</strong> body</p>",
            received_at=datetime(2026, 10, 2, tzinfo=UTC),
        )
        standalone_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="standalone",
            sender="standalone@example.com",
            subject="Standalone email",
            received_at=datetime(2026, 10, 3, tzinfo=UTC),
            direction=ApplicationEmail.Direction.OUTGOING,
        )

        response = self.client.get(
            reverse("application_details"),
            {"application_id": application.pk},
        )

        self.assertContains(response, "Emails")
        self.assertContains(response, "Older email")
        self.assertContains(response, "Newer email")
        self.assertContains(response, "Standalone email")
        self.assertContains(response, "2 messages")
        self.assertContains(response, "Outgoing")
        self.assertContains(response, "Older saved body")
        self.assertContains(response, 'id="application-email-modal-html"', html=False)
        self.assertContains(response, 'data-html-body=""', html=False)
        self.assertContains(
            response,
            'data-html-body="&lt;p&gt;Newer &lt;strong&gt;saved&lt;/strong&gt; body&lt;/p&gt;"',
            html=False,
        )
        self.assertContains(response, "emailModalHtml.srcdoc = button.dataset.htmlBody;", html=False)
        self.assertContains(response, "emailModalBody.textContent = button.dataset.body", html=False)
        content = response.content.decode()
        self.assertLess(content.index("Older email"), content.index("Newer email"))
        self.assertLess(content.index("Standalone email"), content.index("Older email"))
        self.assertEqual(
            response.context["application_email_threads"][0]["messages"],
            [standalone_email],
        )
        self.assertEqual(
            response.context["application_email_threads"][1]["messages"],
            [older_email, newer_email],
        )

    def test_application_details_can_update_saved_email_classification(self) -> None:
        """Verifies the expected behavior."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        application_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="message-1",
            sender="recruiter@example.com",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        response = self.client.post(
            details_url,
            {
                "save_application_email_type": "1",
                "application_email_id": application_email.pk,
                "email_type": ApplicationEmail.EmailType.INTERVIEW,
            },
        )

        self.assertRedirects(response, details_url)
        application_email.refresh_from_db()
        self.assertEqual(application_email.email_type, ApplicationEmail.EmailType.INTERVIEW)

    @patch("app.views.refresh_application_email_html")
    def test_application_details_refreshes_only_saved_email_html(
        self,
        mock_refresh_application_email_html: Any,
    ) -> None:
        """Refreshes HTML without changing the email's application metadata."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        application_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="message-1",
            email_type=ApplicationEmail.EmailType.INTERVIEW,
            sender="recruiter@example.com",
            subject="Interview request",
            body="Plain-text fallback",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        mock_refresh_application_email_html.return_value = True
        details_url = f"{reverse('application_details')}?application_id={application.pk}"

        response = self.client.post(
            details_url,
            {
                "refresh_application_email_html": "1",
                "application_email_id": application_email.pk,
            },
        )

        self.assertRedirects(response, details_url)
        mock_refresh_application_email_html.assert_called_once_with(application_email)
        application_email.refresh_from_db()
        self.assertEqual(application_email.application_id, application.pk)
        self.assertEqual(application_email.email_type, ApplicationEmail.EmailType.INTERVIEW)
        self.assertEqual(application_email.body, "Plain-text fallback")


class InterviewPracticeTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.application = Application.objects.create(
            job_posting=JobPosting.objects.create(
                title="Backend Engineer",
                company_name="Example Co",
                description="Build Django and Python APIs.",
            ),
            cover_letter="I build reliable Python applications.",
        )
        self.interview_email = ApplicationEmail.objects.create(
            application=self.application,
            gmail_message_id="interview-email",
            email_type=ApplicationEmail.EmailType.INTERVIEW,
            subject="Interview details",
            sender="recruiter@example.com",
            body="Prepare for a technical interview about Django.",
            received_at=datetime(2026, 10, 10, tzinfo=UTC),
        )
        self.details_url = f"{reverse('application_details')}?application_id={self.application.pk}"

    @patch("app.views.start_interview")
    @patch("app.views.build_interview_context")
    def test_creating_session_saves_snapshot_and_selected_interview_email(
        self,
        mock_build_context: Any,
        mock_start_interview: Any,
    ) -> None:
        """Verifies the expected behavior."""
        mock_build_context.return_value = {"candidate_background": "Candidate Background"}

        response = self.client.post(
            self.details_url,
            {
                "start_interview_practice": "1",
                "interview_type": InterviewPracticeSession.InterviewType.TECHNICAL,
                "interview_email": self.interview_email.pk,
            },
        )

        session = InterviewPracticeSession.objects.get()
        self.assertEqual(session.application, self.application)
        self.assertEqual(session.interview_email, self.interview_email)
        self.assertEqual(session.context_snapshot, mock_build_context.return_value)
        mock_start_interview.assert_called_once_with(session)
        self.assertRedirects(response, reverse("interview_practice_session", args=[session.pk]))

    @patch("app.views.start_interview")
    @patch("app.views.build_interview_context", return_value={})
    def test_session_rejects_email_from_another_application(self, mock_context: Any, mock_start: Any) -> None:
        """Verifies the expected behavior."""
        other_application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Other", company_name="Other Co")
        )
        other_email = ApplicationEmail.objects.create(
            application=other_application,
            gmail_message_id="other-email",
            email_type=ApplicationEmail.EmailType.INTERVIEW,
            sender="other@example.com",
            received_at=datetime(2026, 10, 10, tzinfo=UTC),
        )

        response = self.client.post(
            self.details_url,
            {"start_interview_practice": "1", "interview_email": other_email.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(InterviewPracticeSession.objects.exists())
        mock_context.assert_not_called()
        mock_start.assert_not_called()

    @patch("app.views.start_interview")
    @patch("app.views.build_interview_context", return_value={})
    def test_session_rejects_non_interview_email(self, mock_context: Any, mock_start: Any) -> None:
        """Verifies the expected behavior."""
        non_interview_email = ApplicationEmail.objects.create(
            application=self.application,
            gmail_message_id="confirmation-email",
            email_type=ApplicationEmail.EmailType.CONFIRMATION,
            sender="recruiter@example.com",
            received_at=datetime(2026, 10, 9, tzinfo=UTC),
        )

        response = self.client.post(
            self.details_url,
            {"start_interview_practice": "1", "interview_email": non_interview_email.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(InterviewPracticeSession.objects.exists())
        mock_context.assert_not_called()
        mock_start.assert_not_called()

    @patch("app.services.interview_practice.build_candidate_background")
    def test_context_snapshot_includes_expected_application_data(self, mock_background: Any) -> None:
        """Verifies the expected behavior."""
        mock_background.return_value = "Candidate Background"
        session = InterviewPracticeSession.objects.create(
            application=self.application,
            interview_email=self.interview_email,
        )

        context = build_interview_context(session)

        self.assertEqual(context["job_posting"]["title"], "Backend Engineer")
        self.assertEqual(context["candidate_background"], "Candidate Background")
        self.assertEqual(context["cover_letter"], self.application.cover_letter)
        self.assertEqual(context["interview_request_email"]["subject"], "Interview details")

    @patch("app.services.interview_practice.build_candidate_background", return_value="Candidate Background")
    def test_context_snapshot_allows_missing_cover_letter_and_interview_email(self, mock_background: Any) -> None:
        """Verifies the expected behavior."""
        self.application.cover_letter = ""
        self.application.save(update_fields=["cover_letter"])
        session = InterviewPracticeSession.objects.create(application=self.application)

        context = build_interview_context(session)

        self.assertEqual(context["cover_letter"], "")
        self.assertIsNone(context["interview_request_email"])

    @patch("app.services.interview_practice._generate_text", return_value="What interests you about this role?")
    def test_start_interview_creates_only_one_opening_question(self, mock_generate: Any) -> None:
        """Verifies the expected behavior."""
        session = InterviewPracticeSession.objects.create(
            application=self.application,
            context_snapshot={"candidate_background": "Snapshot"},
        )

        first_message = start_interview(session)
        second_message = start_interview(session)

        self.assertEqual(first_message, second_message)
        self.assertEqual(session.messages.count(), 1)
        self.assertEqual(first_message.role, InterviewPracticeMessage.Role.ASSISTANT)
        mock_generate.assert_called_once()

    @patch("app.views.generate_interviewer_response", return_value="Tell me about a Django project.")
    def test_message_endpoint_saves_user_and_assistant_messages(self, mock_generate: Any) -> None:
        """Verifies the expected behavior."""
        session = InterviewPracticeSession.objects.create(
            application=self.application,
            context_snapshot={"candidate_background": "Snapshot"},
        )
        InterviewPracticeMessage.objects.create(
            session=session,
            role=InterviewPracticeMessage.Role.ASSISTANT,
            content="What interests you about this role?",
        )

        response = self.client.post(
            reverse("interview_practice_message", args=[session.pk]),
            data=json.dumps({"content": "I enjoy building reliable backend systems."}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(session.messages.values_list("role", "content")),
            [
                ("assistant", "What interests you about this role?"),
                ("user", "I enjoy building reliable backend systems."),
                ("assistant", "Tell me about a Django project."),
            ],
        )
        mock_generate.assert_called_once_with(session)

    @patch("app.views.generate_interviewer_response")
    def test_failed_ai_response_can_retry_without_duplicate_user_message(self, mock_generate: Any) -> None:
        """Verifies the expected behavior."""
        session = InterviewPracticeSession.objects.create(
            application=self.application,
            context_snapshot={"candidate_background": "Snapshot"},
        )
        InterviewPracticeMessage.objects.create(
            session=session,
            role=InterviewPracticeMessage.Role.ASSISTANT,
            content="What interests you about this role?",
        )
        mock_generate.side_effect = [
            InterviewPracticeAPIError("OpenAI unavailable"),
            "What database tradeoffs would you consider?",
        ]
        endpoint = reverse("interview_practice_message", args=[session.pk])

        failed_response = self.client.post(
            endpoint,
            data=json.dumps({"content": "I enjoy building reliable backend systems."}),
            content_type="application/json",
        )
        user_message_id = failed_response.json()["user_message"]["id"]
        retry_response = self.client.post(
            endpoint,
            data=json.dumps({"retry_user_message_id": user_message_id}),
            content_type="application/json",
        )

        self.assertEqual(failed_response.status_code, 502)
        self.assertEqual(retry_response.status_code, 200)
        self.assertEqual(session.messages.filter(role=InterviewPracticeMessage.Role.USER).count(), 1)
        self.assertEqual(session.messages.filter(role=InterviewPracticeMessage.Role.ASSISTANT).count(), 2)

    @patch("app.services.interview_practice._generate_text", return_value="First session question")
    def test_interviewer_response_uses_only_its_own_session_history(self, mock_generate: Any) -> None:
        """Verifies the expected behavior."""
        first_session = InterviewPracticeSession.objects.create(
            application=self.application,
            context_snapshot={"candidate_background": "First snapshot"},
        )
        second_session = InterviewPracticeSession.objects.create(
            application=self.application,
            context_snapshot={"candidate_background": "Second snapshot"},
        )
        InterviewPracticeMessage.objects.create(
            session=first_session,
            role=InterviewPracticeMessage.Role.USER,
            content="First-session response",
        )
        InterviewPracticeMessage.objects.create(
            session=second_session,
            role=InterviewPracticeMessage.Role.USER,
            content="Second-session response",
        )

        generate_interviewer_response(first_session)

        serialized_input = json.dumps(mock_generate.call_args.args[0])
        self.assertIn("First-session response", serialized_input)
        self.assertNotIn("Second-session response", serialized_input)
        self.assertIn("First snapshot", serialized_input)
        self.assertNotIn("Second snapshot", serialized_input)

    @patch("app.views.generate_interview_feedback", return_value="Strengths\n- Clear answers")
    def test_ending_session_saves_feedback_and_blocks_new_messages(self, mock_feedback: Any) -> None:
        """Verifies the expected behavior."""
        session = InterviewPracticeSession.objects.create(
            application=self.application,
            context_snapshot={"candidate_background": "Snapshot"},
        )
        end_response = self.client.post(reverse("end_interview_practice_session", args=[session.pk]))
        session.refresh_from_db()

        self.assertRedirects(end_response, reverse("interview_practice_session", args=[session.pk]))
        self.assertIsNotNone(session.ended_at)
        self.assertEqual(session.feedback, "Strengths\n- Clear answers")
        session_response = self.client.get(
            reverse("interview_practice_session", args=[session.pk])
        )
        self.assertContains(session_response, 'id="interview-feedback-content"', html=False)
        self.assertContains(session_response, 'id="interview-feedback-markdown"', html=False)
        self.assertContains(session_response, 'id="interview-feedback-toggle"', html=False)
        self.assertContains(session_response, 'id="interview-feedback-section"', html=False)
        self.assertContains(session_response, 'class="hidden"', html=False)
        self.assertContains(session_response, "const renderMarkdown = markdown", html=False)
        message_response = self.client.post(
            reverse("interview_practice_message", args=[session.pk]),
            data=json.dumps({"content": "Another answer"}),
            content_type="application/json",
        )
        self.assertEqual(message_response.status_code, 400)
        mock_feedback.assert_called_once_with(session)


class SearchPathHidePropertyTests(TestCase):
    def test_hides_paths_for_disabled_platforms(self) -> None:
        """Verifies the expected behavior."""
        path = SearchPath.objects.create(
            platform=Platform.objects.create(
                name="Disabled platform",
                job_search_enabled=False,
            )
        )

        self.assertTrue(path.hide)

    def test_hides_paths_for_disabled_companies(self) -> None:
        """Verifies the expected behavior."""
        path = SearchPath.objects.create(
            company=Company.objects.create(
                name="Disabled company",
                job_search_enabled=False,
            )
        )

        self.assertTrue(path.hide)

    def test_hides_company_term_paths_when_company_does_not_support_terms(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(
            name="No term searches",
            supports_job_search_terms=False,
        )
        term_path = SearchPath.objects.create(
            company=company,
            search_term=SearchTerm.objects.create(term="Python"),
        )
        unqualified_path = SearchPath.objects.create(company=company)

        self.assertTrue(term_path.hide)
        self.assertFalse(unqualified_path.hide)

    def test_hides_path_with_recent_completed_observation_without_job_posting(self) -> None:
        """Verifies the expected behavior."""
        path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Empty recent search")
        )
        observation = SearchObservation.objects.create(search_path=path, complete=True)
        alternate_source_path = SearchPath.objects.create(
            company=Company.objects.create(name="Alternate source")
        )
        alternate_observation = SearchObservation.objects.create(
            search_path=alternate_source_path,
            complete=True,
        )
        now = timezone.now()
        SearchObservation.objects.filter(pk=observation.pk).update(
            created=now - timedelta(hours=1)
        )
        SearchObservation.objects.filter(pk=alternate_observation.pk).update(created=now)
        path.refresh_from_db()

        self.assertTrue(path.hide)

    def test_does_not_hide_path_when_latest_completed_observation_has_job_posting(self) -> None:
        """Verifies the expected behavior."""
        path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Populated recent search")
        )
        first_posting = JobPosting.objects.create(
            title="First role",
            company_name="Example",
        )
        latest_posting = JobPosting.objects.create(
            title="Latest role",
            company_name="Example",
        )
        first_observation = SearchObservation.objects.create(
            search_path=path,
            job_posting=first_posting,
            complete=True,
        )
        latest_observation = SearchObservation.objects.create(
            search_path=path,
            job_posting=latest_posting,
            complete=True,
        )
        alternate_source_path = SearchPath.objects.create(
            company=Company.objects.create(name="Alternate source")
        )
        alternate_observation = SearchObservation.objects.create(
            search_path=alternate_source_path,
            complete=True,
        )
        now = timezone.now()
        SearchObservation.objects.filter(pk=first_observation.pk).update(
            created=now - timedelta(hours=2)
        )
        SearchObservation.objects.filter(pk=latest_observation.pk).update(
            created=now - timedelta(hours=1)
        )
        SearchObservation.objects.filter(pk=alternate_observation.pk).update(
            created=now
        )
        path.refresh_from_db()

        self.assertFalse(path.hide)

    def test_does_not_hide_path_when_latest_empty_observation_is_older_than_day(self) -> None:
        """Verifies the expected behavior."""
        path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Old empty search")
        )
        observation = SearchObservation.objects.create(search_path=path, complete=True)
        alternate_source_path = SearchPath.objects.create(
            company=Company.objects.create(name="Alternate source")
        )
        alternate_observation = SearchObservation.objects.create(
            search_path=alternate_source_path,
            complete=True,
        )
        now = timezone.now()
        SearchObservation.objects.filter(pk=observation.pk).update(
            created=now - timedelta(days=1, seconds=1)
        )
        SearchObservation.objects.filter(pk=alternate_observation.pk).update(created=now)
        path.refresh_from_db()

        self.assertFalse(path.hide)

    def test_does_not_hide_path_without_completed_observations(self) -> None:
        """Verifies the expected behavior."""
        path = SearchPath.objects.create(
            platform=Platform.objects.create(name="No completed searches")
        )

        self.assertFalse(path.hide)

    def test_preserves_inactive_recent_application_and_source_alternation_rules(self) -> None:
        """Verifies the expected behavior."""
        inactive_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Inactive platform"),
            active=False,
        )
        platform_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Searched platform")
        )
        company = Company.objects.create(name="Recently applied company")
        company_path = SearchPath.objects.create(company=company)
        SearchObservation.objects.create(search_path=platform_path, complete=True)

        self.assertTrue(inactive_path.hide)
        self.assertTrue(platform_path.hide)
        self.assertFalse(company_path.hide)

        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name=company.name,
        )
        Application.objects.create(
            company=company,
            job_posting=job_posting,
            submitted=timezone.now() - timedelta(days=1),
        )

        self.assertTrue(company_path.hide)


class JobSearchPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(self.administrator)

    def test_job_search_hides_recently_applied_company_paths_in_manual_searches(self) -> None:
        """Verifies paths hidden by recent applications cannot be manually searched."""
        company = Company.objects.create(name="Recently Applied Co")
        search_path = SearchPath.objects.create(company=company)
        job_posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name=company.name,
        )
        Application.objects.create(
            company=company,
            job_posting=job_posting,
            submitted=timezone.now() - timedelta(days=1),
        )

        response = self.client.get(reverse("job_search"))

        self.assertEqual(list(response.context["page_obj"].object_list), [])

        search_response = self.client.get(
            reverse("job_search"),
            {"search": str(search_path)},
        )

        self.assertEqual(list(search_response.context["page_obj"].object_list), [])

    def test_job_search_shows_pending_observations_for_current_search_path(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        job_posting = JobPosting.objects.create(
            title="Pending Role",
            company_name="Pending Company",
            description="Pending posting description.",
        )
        pending_observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=job_posting,
            complete=False,
        )

        response = self.client.get(reverse("job_search"))

        self.assertContains(response, "Pending Search Observations")
        self.assertContains(
            response,
            f'data-target="edit-job-posting-modal-{pending_observation.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'name="complete_search_observation" value="{pending_observation.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'data-observation-id="{pending_observation.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            "aria-controls=\"job-posting-description-preview\"\n                                    checked",
            html=False,
        )
        self.assertEqual(
            list(response.context["pending_search_observations"]),
            [pending_observation],
        )

    def test_job_search_adds_job_posting_to_pending_observation(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        observation = SearchObservation.objects.create(
            search_path=pending_path,
            complete=False,
        )

        page_response = self.client.get(reverse("job_search"))
        self.assertContains(
            page_response,
            f'name="add-job-posting-{observation.pk}-title" autocomplete="new-password" class="autofill-blocked" data-form-type="other"',
            html=False,
        )
        self.assertContains(
            page_response,
            f'name="add-job-posting-{observation.pk}-company_name" autocomplete="new-password" class="autofill-blocked" data-form-type="other"',
            html=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                f"add-job-posting-{observation.pk}-title": "Data Engineer",
                f"add-job-posting-{observation.pk}-company_name": "Example Co",
                f"add-job-posting-{observation.pk}-url": "https://jobs.example.com/1",
                f"add-job-posting-{observation.pk}-description": "Build data systems.",
                f"add-job-posting-{observation.pk}-apply_to": "true",
                "add_job_posting": observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        observation.refresh_from_db()
        self.assertEqual(observation.job_posting.title, "Data Engineer")
        self.assertTrue(observation.job_posting.apply_to)

    def test_job_search_edits_job_posting_for_pending_observation(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        posting = JobPosting.objects.create(
            title="Old Title",
            company_name="Example Co",
        )
        observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=posting,
            complete=False,
        )

        page_response = self.client.get(reverse("job_search"))
        self.assertContains(page_response, ">Edit<", html=False)

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                f"edit-job-posting-{observation.pk}-title": "Updated Title",
                f"edit-job-posting-{observation.pk}-company_name": "Updated Co",
                f"edit-job-posting-{observation.pk}-url": "",
                f"edit-job-posting-{observation.pk}-description": "Updated description.",
                f"edit-job-posting-{observation.pk}-apply_to": "false",
                "save_job_posting": observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        posting.refresh_from_db()
        self.assertEqual(posting.title, "Updated Title")
        self.assertFalse(posting.apply_to)

    def test_job_search_includes_description_preview_for_job_postings(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
            description="# Role\n\nBuild **data** systems.",
        )
        observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=posting,
            complete=False,
        )

        response = self.client.get(reverse("job_search"))

        self.assertContains(response, "job-posting-description-preview")
        self.assertContains(response, "AI Recommend Apply")
        self.assertContains(response, "AI Evaluate")
        self.assertContains(response, "AI Explanation")
        self.assertContains(
            response,
            'class="job-posting-description-toggle"',
            html=False,
        )
        self.assertContains(
            response,
            'data-description="# Role',
            html=False,
        )

    def test_job_search_updates_job_posting_apply_to_from_preview(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
            apply_to=None,
        )
        observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=posting,
            complete=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "update_job_posting_apply_to": observation.pk,
                "apply_to": "true",
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        posting.refresh_from_db()
        self.assertTrue(posting.apply_to)

    @patch("app.views.evaluate_job_posting")
    def test_job_search_ai_evaluation_updates_posting_recommendation(self, mock_evaluate: Any) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
            ai_recommend_apply=None,
            apply_to=None,
        )
        observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=posting,
            complete=False,
        )
        mock_evaluate.return_value = JobEvaluation(
            apply=True,
            explanation="The candidate's Python and SQL background matches the role.",
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "update_job_posting_apply_to": observation.pk,
                "evaluate_job_posting": observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        mock_evaluate.assert_called_once_with(posting)
        posting.refresh_from_db()
        self.assertTrue(posting.ai_recommend_apply)
        self.assertTrue(posting.apply_to)
        self.assertEqual(
            posting.ai_explanation,
            "The candidate's Python and SQL background matches the role.",
        )

    def test_job_search_deletes_job_posting_for_pending_observation(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        posting = JobPosting.objects.create(
            title="Data Engineer",
            company_name="Example Co",
        )
        observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=posting,
            complete=False,
        )

        page_response = self.client.get(reverse("job_search"))
        self.assertContains(
            page_response,
            f'name="delete_job_posting" value="{observation.pk}"',
            html=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "delete_job_posting": observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        self.assertFalse(JobPosting.objects.filter(pk=posting.pk).exists())
        observation.refresh_from_db()
        self.assertIsNone(observation.job_posting)

    def test_job_search_marks_current_pending_observation_complete(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        pending_observation = SearchObservation.objects.create(
            search_path=pending_path,
            complete=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "complete_search_observation": pending_observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        pending_observation.refresh_from_db()
        self.assertTrue(pending_observation.complete)

    def test_job_search_completion_creates_application_for_apply_to_posting(self) -> None:
        """Creates an application when a completed posting is marked to apply to."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        job_posting = JobPosting.objects.create(
            title="Application Role",
            company_name="Example Company",
            apply_to=True,
        )
        pending_observation = SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=job_posting,
            complete=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "complete_search_observation": pending_observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        pending_observation.refresh_from_db()
        self.assertTrue(pending_observation.complete)
        self.assertTrue(Application.objects.filter(job_posting=job_posting).exists())

    def test_job_search_deletes_current_pending_observation(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        pending_observation = SearchObservation.objects.create(
            search_path=pending_path,
            complete=False,
        )

        page_response = self.client.get(reverse("job_search"))
        self.assertContains(
            page_response,
            f'name="delete_search_observation" value="{pending_observation.pk}"',
            html=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "delete_search_observation": pending_observation.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        self.assertFalse(
            SearchObservation.objects.filter(pk=pending_observation.pk).exists()
        )

    def test_job_search_search_button_creates_pending_observation(self) -> None:
        """Verifies the expected behavior."""
        search_path = SearchPath.objects.create(
            platform=Platform.objects.create(
                name="Search Platform",
                url="https://platform.example.com",
            )
        )

        page_response = self.client.get(reverse("job_search"))
        self.assertContains(page_response, "<th>Search</th>", html=False)
        self.assertContains(
            page_response,
            f'name="start_search_observation" value="{search_path.pk}"',
            html=False,
        )
        self.assertContains(
            page_response,
            f'data-effective-url="{search_path.effective_url}"',
            html=False,
        )

        response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                "start_search_observation": search_path.pk,
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        self.assertTrue(
            SearchObservation.objects.filter(
                search_path=search_path,
                complete=False,
            ).exists()
        )

    def test_job_search_source_button_opens_and_saves_company_form(self) -> None:
        """Verifies the expected behavior."""
        company = Company.objects.create(name="Example Company")
        search_path = SearchPath.objects.create(company=company)

        page_response = self.client.get(reverse("job_search"))

        self.assertContains(page_response, "<th>Source</th>", html=False)
        self.assertContains(
            page_response,
            'data-target="edit-job-search-source-modal"',
            html=False,
        )
        self.assertContains(page_response, "Edit Company")
        self.assertContains(
            page_response,
            f'name="job-search-company-{company.pk}-name"',
            html=False,
        )

        save_response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                f"job-search-company-{company.pk}-name": "Updated Company",
                f"job-search-company-{company.pk}-website": "",
                f"job-search-company-{company.pk}-linkedin_url": "",
                f"job-search-company-{company.pk}-email": "",
                f"job-search-company-{company.pk}-phone": "",
                f"job-search-company-{company.pk}-description": "",
                f"job-search-company-{company.pk}-job_search_enabled": "on",
                f"job-search-company-{company.pk}-supports_job_search_terms": "",
                "save_source_company": company.pk,
            },
        )

        self.assertRedirects(save_response, f"{reverse('job_search')}?page=1")
        company.refresh_from_db()
        self.assertEqual(company.name, "Updated Company")
        self.assertEqual(SearchPath.objects.get(pk=search_path.pk).company, company)

    def test_job_search_source_button_opens_and_saves_platform_form(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(name="Example Platform")
        search_path = SearchPath.objects.create(platform=platform)

        page_response = self.client.get(reverse("job_search"))

        self.assertContains(page_response, "Edit Platform")
        self.assertContains(
            page_response,
            f'name="job-search-platform-{platform.pk}-name"',
            html=False,
        )

        save_response = self.client.post(
            reverse("job_search"),
            {
                "page": "1",
                f"job-search-platform-{platform.pk}-name": "Updated Platform",
                f"job-search-platform-{platform.pk}-url": "https://platform.example.com",
                f"job-search-platform-{platform.pk}-job_search_enabled": "on",
                "save_source_platform": platform.pk,
            },
        )

        self.assertRedirects(save_response, f"{reverse('job_search')}?page=1")
        platform.refresh_from_db()
        self.assertEqual(platform.name, "Updated Platform")
        self.assertEqual(platform.url, "https://platform.example.com")
        self.assertEqual(SearchPath.objects.get(pk=search_path.pk).platform, platform)

    def test_job_search_sorts_pending_paths_before_lower_alpha_paths(self) -> None:
        """Verifies the expected behavior."""
        pending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Pending Platform")
        )
        nonpending_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Nonpending Platform")
        )
        latest_company_path = SearchPath.objects.create(
            company=Company.objects.create(name="Latest Company")
        )
        successful_posting = JobPosting.objects.create(
            title="Success",
            company_name="Example",
            apply_to=True,
        )
        unsuccessful_posting = JobPosting.objects.create(
            title="Unsuccessful",
            company_name="Example",
            apply_to=False,
        )
        SearchObservation.objects.create(
            search_path=pending_path,
            job_posting=unsuccessful_posting,
            complete=True,
        )
        SearchObservation.objects.create(search_path=pending_path, complete=False)
        SearchObservation.objects.create(
            search_path=nonpending_path,
            job_posting=successful_posting,
            complete=True,
        )
        latest_observation = SearchObservation.objects.create(
            search_path=latest_company_path,
            complete=True,
        )
        SearchObservation.objects.filter(pk=latest_observation.pk).update(
            created=timezone.now() + timedelta(days=1)
        )

        response = self.client.get(reverse("job_search"))

        self.assertEqual(response.context["formset"].forms[0].instance.pk, pending_path.pk)
        self.assertTrue(response.context["formset"].forms[0].instance.pending)
        self.assertGreater(pending_path.alpha, nonpending_path.alpha)

    def test_job_search_filters_search_paths_by_text(self) -> None:
        """Verifies the expected behavior."""
        matching_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Alpha Platform")
        )
        SearchPath.objects.create(
            platform=Platform.objects.create(name="Beta Platform")
        )

        response = self.client.get(reverse("job_search"), {"search": "alpha"})

        self.assertContains(response, "Search SearchPath")
        self.assertContains(response, 'name="search" value="alpha"', html=False)
        self.assertContains(response, 'list="search-path-search-options"', html=False)
        self.assertContains(
            response,
            f'<option value="{matching_path}"></option>',
            html=False,
        )
        self.assertContains(response, str(matching_path))
        self.assertEqual(response.context["formset"].forms[0].instance.pk, matching_path.pk)
        self.assertContains(
            response,
            f"window.location.href='{reverse('job_search')}'",
            html=False,
        )

    def test_search_path_effective_url_prefers_its_url_then_its_source_url(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(
            name="Example Platform",
            url="https://platform.example.com",
        )
        search_path = SearchPath.objects.create(platform=platform)

        self.assertEqual(search_path.effective_url, platform.url)

        search_path.url = "https://search.example.com"
        self.assertEqual(search_path.effective_url, search_path.url)

    def test_job_search_sorts_equal_alpha_paths_by_name(self) -> None:
        """Verifies the expected behavior."""
        later_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Zebra Platform")
        )
        first_path = SearchPath.objects.create(
            platform=Platform.objects.create(name="Alpha Platform")
        )

        response = self.client.get(reverse("job_search"))

        self.assertContains(response, str(first_path))
        self.assertEqual(response.context["formset"].forms[0].instance.pk, first_path.pk)

    def test_job_search_uses_constant_queries_for_many_search_paths(self) -> None:
        """Verifies the expected behavior."""
        platforms = [Platform(name=f"Platform {index}") for index in range(12)]
        Platform.objects.bulk_create(platforms)
        SearchPath.objects.bulk_create(
            [SearchPath(platform=platform) for platform in platforms]
        )

        # The authenticated request has two session/user queries and three
        # page queries; adding paths must not increase that fixed total.
        with self.assertNumQueries(5):
            response = self.client.get(reverse("job_search"))

        self.assertEqual(response.status_code, 200)

    def test_job_search_filters_hidden_paths_and_sorts_visible_paths_by_alpha(self) -> None:
        """Verifies the expected behavior."""
        low_platform = Platform.objects.create(name="Low Alpha Platform")
        high_platform = Platform.objects.create(name="High Alpha Platform")
        company = Company.objects.create(name="Most Recently Searched Company")
        low_path = SearchPath.objects.create(
            platform=low_platform,
            url="https://low-alpha.example.com",
        )
        high_path = SearchPath.objects.create(platform=high_platform)
        hidden_path = SearchPath.objects.create(company=company)
        success_posting = JobPosting.objects.create(
            title="Success",
            company_name="Example",
            apply_to=True,
        )
        unsuccessful_posting = JobPosting.objects.create(
            title="Unsuccessful",
            company_name="Example",
            apply_to=False,
        )
        SearchObservation.objects.create(
            search_path=low_path,
            job_posting=success_posting,
            complete=True,
        )
        SearchObservation.objects.create(
            search_path=high_path,
            job_posting=unsuccessful_posting,
            complete=True,
        )
        latest_observation = SearchObservation.objects.create(
            search_path=hidden_path,
            complete=True,
        )
        SearchObservation.objects.filter(pk=latest_observation.pk).update(
            created=timezone.now() + timedelta(days=1)
        )

        first_page = self.client.get(reverse("job_search"))
        second_page = self.client.get(reverse("job_search"), {"page": 2})

        self.assertEqual(first_page.status_code, 200)
        self.assertContains(first_page, "Job Search")
        self.assertContains(first_page, "Success Count")
        self.assertContains(first_page, "Observation Count")
        self.assertContains(first_page, "Success Probability")
        self.assertContains(first_page, str(low_path))
        self.assertContains(first_page, f'href="{low_path.url}"', html=False)
        self.assertContains(first_page, "Job Search 1 of 2")
        self.assertEqual(first_page.context["formset"].forms[0].instance.pk, low_path.pk)
        self.assertContains(second_page, str(high_path))
        self.assertContains(second_page, "Job Search 2 of 2")

    def test_job_search_manual_search_respects_search_path_hide(self) -> None:
        """Verifies manual searches and options exclude paths hidden by their source."""
        company = Company.objects.create(
            name="Candid Health",
            supports_job_search_terms=True,
        )
        search_term = SearchTerm.objects.create(term="Python Developer")
        hidden_path = SearchPath.objects.create(
            company=company,
            search_term=search_term,
        )
        company_only_path = SearchPath.objects.create(company=company)

        company.supports_job_search_terms = False
        company.save(update_fields=["supports_job_search_terms"])
        hidden_path.refresh_from_db()
        company_only_path.refresh_from_db()

        self.assertTrue(hidden_path.hide)
        self.assertFalse(company_only_path.hide)

        default_response = self.client.get(reverse("job_search"))
        search_response = self.client.get(
            reverse("job_search"),
            {"search": str(hidden_path)},
        )
        company_only_response = self.client.get(
            reverse("job_search"),
            {"search": str(company_only_path)},
        )

        self.assertNotContains(
            default_response,
            f'<option value="{hidden_path}"></option>',
            html=False,
        )
        self.assertContains(
            default_response,
            f'<option value="{company_only_path}"></option>',
            html=False,
        )
        self.assertEqual(
            default_response.context["formset"].forms[0].instance.pk,
            company_only_path.pk,
        )
        self.assertEqual(search_response.context["formset"].forms, [])
        self.assertEqual(
            company_only_response.context["formset"].forms[0].instance.pk,
            company_only_path.pk,
        )

    def test_job_search_saves_the_current_search_path_formset(self) -> None:
        """Verifies the expected behavior."""
        platform = Platform.objects.create(name="Example Platform")
        search_path = SearchPath.objects.create(platform=platform)

        response = self.client.post(
            reverse("job_search"),
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": search_path.pk,
                "form-0-url": "https://jobs.example.com",
                "form-0-active": "on",
                "page": "1",
                "save_search_path": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('job_search')}?page=1")
        search_path.refresh_from_db()
        self.assertEqual(search_path.url, "https://jobs.example.com")


class RecruiterPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_recruiters_wait_column_displays_months(self) -> None:
        """Verifies the expected behavior."""
        Recruiter.objects.create(
            name="Ada Recruiter",
            wait=timedelta(days=15),
        )

        response = self.client.get(reverse("recruiters"))

        self.assertContains(response, "0.5 months")
        self.assertNotContains(response, "15 days")

    def test_recruiters_page_adds_recruiter_and_selects_it(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.post(
            reverse("recruiters"),
            {
                "page": "1",
                "new-name": "Ada Recruiter",
                "new-linkedin_url": "https://www.linkedin.com/in/ada-recruiter",
                "new-email": "ada@example.com",
                "new-phone": "555-0100",
                "new-wait_0": "0",
                "new-wait_1": "1",
                "new-wait_2": "0",
                "add_recruiter": "1",
            },
        )

        recruiter = Recruiter.objects.get(name="Ada Recruiter")
        self.assertRedirects(
            response,
            f"{reverse('recruiters')}?page=1&recruiter_id={recruiter.pk}",
        )

    def test_recruiter_invitation_uses_recruiter_specific_message(self) -> None:
        """Verifies the expected behavior."""
        recruiter = Recruiter.objects.create(name="Ada Recruiter")

        response = self.client.get(
            reverse("recruiters"),
            {"invited_recruiter": recruiter.pk},
        )

        self.assertContains(
            response,
            "Hello Ada! I have a Master's in Data Science, and I am looking "
            "for software engineer roles focused in Python and SQL. Are you currently "
            "recruiting for those kind of roles?",
        )
        self.assertNotContains(response, "Hello Ada Recruiter!")

    def test_recruiters_page_creates_company_search_paths(self) -> None:
        """Verifies the expected behavior."""
        recruiter = Recruiter.objects.create(name="Ada Recruiter")
        active_search_term = SearchTerm.objects.create(term="Python")

        response = self.client.post(
            reverse("recruiters"),
            {
                "page": "1",
                "new-company-name": "Recruiting Company",
                "new-company-job_search_enabled": "on",
                "new-company-supports_job_search_terms": "on",
                "add_new_company": recruiter.pk,
            },
        )

        company = Company.objects.get(name="Recruiting Company")
        self.assertRedirects(response, f"{reverse('recruiters')}?page=1")
        self.assertEqual(list(recruiter.companies.all()), [company])
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term__isnull=True).exists()
        )
        self.assertTrue(
            SearchPath.objects.filter(company=company, search_term=active_search_term).exists()
        )

    @patch("app.views.sync_professional_connect")
    def test_recruiter_connection_uses_shared_connect_without_professional(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        recruiter = Recruiter.objects.create(name="Ada Recruiter")
        professional = Professional.objects.create(name="Ada Professional")
        mock_sync.return_value = {"meeting": {"status": "created"}}

        response = self.client.post(
            reverse("recruiters"),
            {
                "page": "1",
                "recruiter_id": recruiter.pk,
                "new-connection-invite_date": "2026-09-12",
                "new-connection-meeting_at": "2026-09-13T10:00",
                "add_connection": recruiter.pk,
            },
        )

        connection = Connect.objects.get(recruiter=recruiter)
        self.assertRedirects(response, f"{reverse('recruiters')}?page=1&recruiter_id={recruiter.pk}")
        self.assertIsNone(connection.professional)
        self.assertNotEqual(connection.professional_id, professional.pk)
        self.assertEqual(list(recruiter.connects.all()), [connection])
        mock_sync.assert_called_once_with(connection)

    @patch("app.views.sync_professional_connect")
    def test_recruiter_connection_conflicts_with_professional_meeting(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        mountain_timezone = ZoneInfo("America/Denver")
        professional = Professional.objects.create(name="Ada Professional")
        recruiter = Recruiter.objects.create(name="Ada Recruiter")
        Connect.objects.create(
            professional=professional,
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 15, 10, 0, tzinfo=mountain_timezone),
        )

        response = self.client.post(
            reverse("recruiters"),
            {
                "page": "1",
                "recruiter_id": recruiter.pk,
                "new-connection-invite_date": "2026-09-15",
                "new-connection-meeting_at": "2026-09-15T09:30",
                "add_connection": recruiter.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This meeting conflicts with")
        self.assertFalse(Connect.objects.filter(recruiter=recruiter).exists())
        mock_sync.assert_not_called()


class DirectionsPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.professional = Professional.objects.create(name="Ada Lovelace")
        self.recruiter = Recruiter.objects.create(name="Grace Hopper")

    def test_directions_are_grouped_and_sorted_by_meeting_date(self) -> None:
        """Verifies the expected behavior."""
        later_connection = Connect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 16, 9, 0, tzinfo=UTC),
        )
        earlier_connection = Connect.objects.create(
            recruiter=self.recruiter,
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=UTC),
        )
        undated_connection = Connect.objects.create(professional=self.professional)
        later = Direction.objects.create(
            connect=later_connection,
            description="Later unresolved direction",
        )
        earlier = Direction.objects.create(
            connect=earlier_connection,
            description="Earlier unresolved direction",
        )
        undated = Direction.objects.create(
            connect=undated_connection,
            description="Undated unresolved direction",
        )
        resolved = Direction.objects.create(
            connect=earlier_connection,
            description="Resolved direction",
            resolved=True,
        )
        self.client.force_login(self.administrator)

        response = self.client.get(reverse("directions"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1>Directions</h1>", html=False)
        self.assertContains(response, "<th>Edit</th>", html=False)
        self.assertContains(response, 'class="edit-direction-button"', html=False)
        self.assertContains(response, 'id="edit-direction-modal"', html=False)
        self.assertContains(response, "Ada Lovelace")
        self.assertContains(response, "Grace Hopper")
        self.assertNotContains(response, "Professional: Ada Lovelace")
        self.assertNotContains(response, "Recruiter: Grace Hopper")
        self.assertEqual(
            response.context["unresolved_directions"],
            [earlier, later, undated],
        )
        self.assertEqual(response.context["resolved_directions"], [resolved])

        update_response = self.client.post(
            reverse("directions"),
            {
                "direction_id": earlier.pk,
                "description": "Updated direction",
                "resolved": "on",
            },
        )

        self.assertRedirects(update_response, reverse("directions"))
        earlier.refresh_from_db()
        self.assertEqual(earlier.description, "Updated direction")
        self.assertTrue(earlier.resolved)

        delete_response = self.client.post(
            reverse("directions"),
            {
                "direction_id": later.pk,
                "delete_direction": "1",
            },
        )

        self.assertRedirects(delete_response, reverse("directions"))
        self.assertFalse(Direction.objects.filter(pk=later.pk).exists())

    def test_directions_page_requires_career_administrator(self) -> None:
        """Verifies the expected behavior."""
        self.assertEqual(self.client.get(reverse("directions")).status_code, 403)


class ConnectionsCalendarTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)
        self.professional = Professional.objects.create(name="Calendar Professional")

    def test_connections_page_includes_editable_fullcalendar(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.get(reverse("connections"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="connections-calendar"')
        self.assertContains(response, 'data-date-mode="meeting"')
        self.assertContains(response, 'data-date-mode="invite-professionals"')
        self.assertContains(response, 'data-date-mode="invite-recruiters"')
        self.assertContains(response, 'data-date-mode="to-review"')
        self.assertContains(response, 'id="connections-weekly-total"')
        self.assertContains(response, "invite-date-mode")
        self.assertContains(response, "FullCalendar.Calendar")
        self.assertContains(response, "firstDay: 1")
        self.assertContains(response, "editable: true")
        self.assertContains(response, "eventClick(info)")
        self.assertContains(response, 'id="connection-edit-modal"')
        self.assertContains(response, 'id="connection-meeting-at" type="datetime-local" autocomplete="off"', html=False)
        self.assertContains(response, 'id="connection-invite-date-display"', html=False)
        self.assertContains(response, 'id="connection-edit-form" class="connection-edit-dialog" autocomplete="off"', html=False)
        self.assertContains(response, 'meetingAtInput.classList.toggle("hidden", inviteMode)')
        self.assertContains(response, 'id="connection-meeting-end"')
        self.assertContains(response, 'id="connection-description"')
        self.assertContains(response, 'id="connection-rating"')
        self.assertContains(response, 'id="connection-notes"')
        self.assertContains(response, 'id="connection-edit-delete"')
        self.assertNotContains(response, "Sync to Google Calendar")
        self.assertContains(response, 'id="connection-directions-button"')
        self.assertContains(response, 'id="directions-panel"')
        self.assertContains(response, "direction-delete-button")
        self.assertContains(response, ">Description<")
        self.assertContains(response, "eventDrop(info)")
        self.assertContains(response, "draggedMeetingTimes(info)")
        self.assertContains(response, "eventDateTimeInputValue(event)")
        self.assertContains(response, "info.revert()")
        self.assertContains(response, "window.alert(error.message)")
        self.assertContains(response, 'event.target.closest(".connection-panels")')
        self.assertContains(response, reverse("connection_events"))

    def test_connection_events_returns_only_scheduled_connections(self) -> None:
        """Verifies the expected behavior."""
        scheduled_at = datetime(2026, 9, 15, 14, 20, tzinfo=UTC)
        scheduled = ProfessionalConnect.objects.create(
            professional=self.professional,
            invite_date=date(2026, 9, 1),
            meeting_at=scheduled_at,
            description="Career discussion",
        )
        ProfessionalConnect.objects.create(
            professional=self.professional,
            invite_date=date(2026, 9, 2),
        )

        response = self.client.get(reverse("connection_events"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {
                    "id": str(scheduled.pk),
                    "title": "Career discussion",
                    "start": "2026-09-15T08:20:00",
                    "end": "2026-09-15T09:20:00",
                    "allDay": False,
                    "extendedProps": {
                        "status": scheduled.status,
                        "description": "Career discussion",
                        "rating": None,
                        "notes": "",
                    },
                }
            ],
        )

    @patch("app.views.sync_professional_connect")
    def test_calendar_update_rejects_overlapping_meeting_before_google_sync(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        mountain_timezone = ZoneInfo("America/Denver")
        ProfessionalConnect.objects.create(
            professional=self.professional,
            description="Existing connection",
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 15, 10, 0, tzinfo=mountain_timezone),
        )
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            description="Moved connection",
            meeting_at=datetime(2026, 9, 15, 11, 0, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 15, 12, 0, tzinfo=mountain_timezone),
        )
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "start": "2026-09-15T09:30:00",
                    "meeting_end": "2026-09-15T10:30:00",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("conflicts with", response.json()["error"])
        connection.refresh_from_db()
        self.assertEqual(
            timezone.localtime(connection.meeting_at, mountain_timezone),
            datetime(2026, 9, 15, 11, 0, tzinfo=mountain_timezone),
        )
        mock_sync.assert_not_called()

    @patch("app.views.sync_professional_connect")
    def test_connection_event_update_saves_then_syncs_to_google_calendar(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 15, 16, 30, tzinfo=UTC),
        )
        mock_sync.return_value = {
            "meeting": {"status": "updated", "message": "Meeting updated."},
        }
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(
            get_user_model().objects.get(username=settings.CAREER_ADMIN_USERNAME)
        )
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value
        updated_at = datetime(2026, 9, 20, 18, 45, tzinfo=UTC)

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "start": updated_at.isoformat(),
                    "description": "Follow-up call",
                    "rating": 4,
                    "notes": "Discussed next steps.",
                    "meeting_end": "2026-09-20T20:15:00+00:00",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        connection.refresh_from_db()
        self.assertEqual(connection.meeting_at, updated_at)
        self.assertEqual(
            connection.meeting_end,
            datetime(2026, 9, 20, 20, 15, tzinfo=UTC),
        )
        self.assertEqual(connection.description, "Follow-up call")
        self.assertEqual(connection.rating, 4)
        self.assertEqual(connection.notes, "Discussed next steps.")
        self.assertEqual(response.json()["status"], connection.status)
        self.assertEqual(
            response.json()["sync_message"],
            "Connection saved and synchronized to Google Calendar.",
        )
        self.assertFalse(response.json()["sync_failed"])
        mock_sync.assert_called_once_with(connection)

    @patch("app.views.sync_professional_connect")
    def test_connection_event_update_preserves_save_when_google_sync_fails(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 15, 16, 30, tzinfo=UTC),
        )
        mock_sync.return_value = {
            "meeting": {"status": "error", "message": "Google API unavailable."},
        }
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "start": "2026-09-20T18:45:00+00:00",
                    "meeting_end": "2026-09-20T19:45:00+00:00",
                    "notes": "Saved locally",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["sync_message"],
            "Connection saved, but Google Calendar sync failed.",
        )
        self.assertTrue(response.json()["sync_failed"])
        connection.refresh_from_db()
        self.assertEqual(connection.notes, "Saved locally")

    @patch("app.views.sync_professional_connect")
    def test_connection_event_update_interprets_naive_datetime_as_mountain_time(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(professional=self.professional)
        mock_sync.return_value = {
            "meeting": {"status": "created", "message": "Meeting created."}
        }
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "start": "2026-09-10T08:20",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        connection.refresh_from_db()
        self.assertEqual(
            timezone.localtime(connection.meeting_at, ZoneInfo("America/Denver")),
            datetime(2026, 9, 10, 8, 20, tzinfo=ZoneInfo("America/Denver")),
        )

    @patch("app.views.sync_professional_connect")
    def test_connection_event_date_update_preserves_mountain_clock_times(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        mountain_timezone = ZoneInfo("America/Denver")
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 10, 8, 20, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 10, 9, 20, tzinfo=mountain_timezone),
        )
        mock_sync.return_value = {
            "meeting": {"status": "updated", "message": "Meeting updated."}
        }
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "start": "2026-09-11T08:20:00",
                    "meeting_end": "2026-09-11T09:20:00",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        connection.refresh_from_db()
        self.assertEqual(
            timezone.localtime(connection.meeting_at, mountain_timezone),
            datetime(2026, 9, 11, 8, 20, tzinfo=mountain_timezone),
        )
        self.assertEqual(
            timezone.localtime(connection.meeting_end, mountain_timezone),
            datetime(2026, 9, 11, 9, 20, tzinfo=mountain_timezone),
        )
        mock_sync.assert_called_once_with(connection)

    def test_connection_events_supports_all_day_invite_date_mode(self) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            invite_date=date(2026, 9, 15),
            description="Invite conversation",
        )
        ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 16, 16, 30, tzinfo=UTC),
            description="Meeting only",
        )

        response = self.client.get(
            reverse("connection_events"),
            {"date_mode": "invite"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 1)
        event = response.json()[0]
        self.assertEqual(event["id"], str(connection.pk))
        self.assertEqual(event["title"], "Invite conversation")
        self.assertEqual(event["start"], "2026-09-15")
        self.assertTrue(event["allDay"])

    def test_connection_events_split_invites_by_relationship_type(self) -> None:
        """Verifies the expected behavior."""
        recruiter = Recruiter.objects.create(name="Calendar Recruiter")
        professional_invite = Connect.objects.create(
            professional=self.professional,
            invite_date=date(2026, 9, 15),
            description="Professional invite",
        )
        recruiter_invite = Connect.objects.create(
            recruiter=recruiter,
            invite_date=date(2026, 9, 15),
            description="Recruiter invite",
        )

        professional_response = self.client.get(
            reverse("connection_events"),
            {"date_mode": "invite-professionals"},
        )
        recruiter_response = self.client.get(
            reverse("connection_events"),
            {"date_mode": "invite-recruiters"},
        )

        self.assertEqual(
            [event["id"] for event in professional_response.json()],
            [str(professional_invite.pk)],
        )
        self.assertEqual(
            [event["id"] for event in recruiter_response.json()],
            [str(recruiter_invite.pk)],
        )

    def test_connection_events_to_review_includes_incomplete_meetings_in_order(self) -> None:
        """Verifies the expected behavior."""
        first = Connect.objects.create(
            professional=self.professional,
            description="Needs notes",
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=UTC),
            rating=4,
            notes="",
        )
        second = Connect.objects.create(
            professional=self.professional,
            description="Needs rating",
            meeting_at=datetime(2026, 9, 16, 9, 0, tzinfo=UTC),
            notes="Complete notes",
        )
        Connect.objects.create(
            professional=self.professional,
            description="Reviewed",
            meeting_at=datetime(2026, 9, 17, 9, 0, tzinfo=UTC),
            rating=5,
            notes="Complete notes",
        )
        Connect.objects.create(
            professional=self.professional,
            description="No meeting",
            rating=None,
            notes="",
        )

        response = self.client.get(
            reverse("connection_events"),
            {"date_mode": "to-review"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [event["id"] for event in response.json()],
            [str(first.pk), str(second.pk)],
        )

    @patch("app.views.sync_professional_connect")
    def test_connection_to_review_mode_saves_as_a_meeting(self, mock_sync: Any) -> None:
        """Verifies the expected behavior."""
        connection = Connect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=UTC),
        )
        mock_sync.return_value = {
            "meeting": {"status": "updated", "message": "Meeting updated."},
        }
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(
            get_user_model().objects.get(username=settings.CAREER_ADMIN_USERNAME)
        )
        page_response = csrf_client.get(reverse("connections"))

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "date_mode": "to-review",
                    "start": "2026-09-15T09:00:00",
                    "meeting_end": "2026-09-15T10:00:00",
                    "rating": 5,
                    "notes": "Completed follow-up notes.",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=page_response.cookies["csrftoken"].value,
        )

        self.assertEqual(response.status_code, 200)
        connection.refresh_from_db()
        self.assertEqual(connection.rating, 5)
        self.assertEqual(connection.notes, "Completed follow-up notes.")
        mock_sync.assert_called_once_with(connection)

    def test_connection_weekly_total_uses_the_active_date_mode(self) -> None:
        """Verifies the expected behavior."""
        today = timezone.localdate()
        week_start = today - timedelta(days=today.weekday())
        in_week_meeting = datetime.combine(
            week_start,
            datetime.min.time(),
            tzinfo=ZoneInfo("America/Denver"),
        )
        ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=in_week_meeting,
        )
        ProfessionalConnect.objects.create(
            professional=self.professional,
            invite_date=week_start + timedelta(days=1),
        )
        ProfessionalConnect.objects.create(
            professional=self.professional,
            invite_date=week_start - timedelta(days=1),
        )

        meeting_response = self.client.get(reverse("connection_weekly_total"))
        invite_response = self.client.get(
            reverse("connection_weekly_total"),
            {"date_mode": "invite"},
        )

        self.assertEqual(meeting_response.json(), {"total": 1})
        self.assertEqual(invite_response.json(), {"total": 1})

    @patch("app.views.sync_professional_connect")
    def test_connection_invite_date_update_requires_csrf_and_updates_invite_date(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        meeting_at = datetime(2026, 9, 15, 16, 30, tzinfo=UTC)
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            invite_date=date(2026, 9, 1),
            meeting_at=meeting_at,
        )
        mock_sync.return_value = {
            "meeting": {"status": "updated", "message": "Meeting updated."}
        }
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {
                    "id": connection.pk,
                    "start": "2026-09-20",
                    "date_mode": "invite",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        connection.refresh_from_db()
        self.assertEqual(connection.invite_date, date(2026, 9, 20))
        self.assertEqual(connection.meeting_at, meeting_at)

    @patch("app.views.delete_meeting_event")
    def test_connection_event_delete_requires_csrf_and_deletes_connection(
        self, mock_delete_meeting_event: Any
    ) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 15, 16, 30, tzinfo=UTC),
            google_meeting_event_id="google-event-id",
        )
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("delete_connection"),
            data=json.dumps({"id": connection.pk}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ProfessionalConnect.objects.filter(pk=connection.pk).exists())
        mock_delete_meeting_event.assert_called_once()

    @patch("app.views.sync_professional_connect")
    def test_connection_event_update_removes_google_event_when_meeting_is_cleared(
        self, mock_sync: Any
    ) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 15, 16, 30, tzinfo=UTC),
            google_meeting_event_id="google-event-id",
        )
        mock_sync.return_value = {
            "meeting": {
                "status": "deleted",
                "message": "Meeting deleted from Google Calendar.",
            },
        }
        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value

        response = csrf_client.post(
            reverse("update_connection_meeting"),
            data=json.dumps(
                {"id": connection.pk, "start": "", "clear_meeting": True}
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["removed_from_calendar"])
        connection.refresh_from_db()
        self.assertIsNone(connection.meeting_at)
        self.assertIsNone(connection.meeting_end)
        mock_sync.assert_called_once_with(connection)

    def test_connection_directions_can_be_loaded_added_and_resolved(self) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=datetime(2026, 9, 15, 16, 30, tzinfo=UTC),
        )
        direction = Direction.objects.create(
            connect=connection,
            description="Review the portfolio.",
        )

        response = self.client.get(
            reverse("connection_directions", args=[connection.pk])
        )

        self.assertEqual(
            response.json(),
            {
                "directions": [
                    {
                        "id": direction.pk,
                        "description": "Review the portfolio.",
                        "resolved": False,
                    }
                ]
            },
        )

        csrf_client = Client(enforce_csrf_checks=True)
        page_response = csrf_client.get(reverse("connections"))
        csrf_token = page_response.cookies["csrftoken"].value
        add_response = csrf_client.post(
            reverse("connection_directions", args=[connection.pk]),
            data=json.dumps({"description": "Send follow-up questions."}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(add_response.status_code, 200)
        new_direction = Direction.objects.get(description="Send follow-up questions.")
        self.assertEqual(new_direction.connect, connection)

        update_response = csrf_client.post(
            reverse("update_direction", args=[direction.pk]),
            data=json.dumps({"resolved": True}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(update_response.status_code, 200)
        direction.refresh_from_db()
        self.assertTrue(direction.resolved)

        delete_response = csrf_client.post(
            reverse("delete_direction", args=[direction.pk]),
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(delete_response.status_code, 200)
        self.assertFalse(Direction.objects.filter(pk=direction.pk).exists())


class GoogleCalendarSyncTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        self.professional = Professional.objects.create(name="Calendar Professional")

    def test_professional_connect_defaults_meeting_end_to_one_hour(self) -> None:
        """Verifies the expected behavior."""
        meeting_at = datetime(2026, 9, 15, 16, 30, tzinfo=UTC)
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=meeting_at,
        )
        custom_end = meeting_at + timedelta(hours=2)
        custom_connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            meeting_at=meeting_at + timedelta(hours=2),
            meeting_end=custom_end + timedelta(hours=2),
        )
        no_meeting = ProfessionalConnect.objects.create(professional=self.professional)

        self.assertEqual(connection.meeting_end, meeting_at + timedelta(hours=1))
        self.assertEqual(
            custom_connection.meeting_end,
            custom_end + timedelta(hours=2),
        )
        self.assertIsNone(no_meeting.meeting_end)

    def test_meeting_overlap_validation_allows_adjacent_meetings(self) -> None:
        """Verifies the expected behavior."""
        mountain_timezone = ZoneInfo("America/Denver")
        ProfessionalConnect.objects.create(
            professional=self.professional,
            description="First connection",
            meeting_at=datetime(2026, 9, 15, 9, 0, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 15, 10, 0, tzinfo=mountain_timezone),
        )
        adjacent = ProfessionalConnect.objects.create(
            professional=self.professional,
            description="Adjacent connection",
            meeting_at=datetime(2026, 9, 15, 10, 0, tzinfo=mountain_timezone),
            meeting_end=datetime(2026, 9, 15, 11, 0, tzinfo=mountain_timezone),
        )
        conflicting = ProfessionalConnect(
            professional=self.professional,
            description="Overlapping connection",
            meeting_at=datetime(2026, 9, 15, 9, 30, tzinfo=mountain_timezone),
        )

        with self.assertRaises(ValidationError) as error:
            conflicting.save()

        self.assertIsNotNone(adjacent.pk)
        self.assertIn("First connection", str(error.exception))
        self.assertIn("conflicts with", str(error.exception))

    def test_meeting_sync_creates_then_updates_one_google_event(self) -> None:
        """Verifies the expected behavior."""
        meeting_at = datetime(2026, 9, 15, 16, 30, tzinfo=UTC)
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            description="Ian x Calendar Professional",
            meeting_at=meeting_at,
        )
        service = MagicMock()
        service.events.return_value.insert.return_value.execute.return_value = {
            "id": "meeting-event-id"
        }

        created_result = sync_meeting_event(connection, service=service)

        self.assertEqual(created_result["status"], "created")
        connection.refresh_from_db()
        self.assertEqual(connection.google_meeting_event_id, "meeting-event-id")
        insert_body = service.events.return_value.insert.call_args.kwargs["body"]
        self.assertEqual(insert_body["summary"], "Ian x Calendar Professional")
        self.assertEqual(
            insert_body["start"]["dateTime"],
            timezone.localtime(meeting_at, ZoneInfo("America/Denver")).isoformat(),
        )
        self.assertEqual(
            insert_body["end"]["dateTime"],
            timezone.localtime(
                meeting_at + timedelta(hours=1), ZoneInfo("America/Denver")
            ).isoformat(),
        )
        self.assertEqual(insert_body["start"]["timeZone"], "America/Denver")
        self.assertEqual(insert_body["end"]["timeZone"], "America/Denver")

        updated_result = sync_meeting_event(connection, service=service)

        self.assertEqual(updated_result["status"], "updated")
        service.events.return_value.update.assert_called_once_with(
            calendarId="primary",
            eventId="meeting-event-id",
            body=insert_body,
        )

    def test_meeting_sync_deletes_linked_event_when_meeting_is_removed(self) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            google_meeting_event_id="meeting-event-id",
        )
        service = MagicMock()

        result = sync_meeting_event(connection, service=service)

        self.assertEqual(result["status"], "deleted")
        service.events.return_value.delete.assert_called_once_with(
            calendarId="primary",
            eventId="meeting-event-id",
        )
        connection.refresh_from_db()
        self.assertEqual(connection.google_meeting_event_id, "")

    @patch("app.services.google_calendar.get_calendar_service")
    def test_invite_only_connection_does_not_sync_to_google_calendar(self, mock_service: Any) -> None:
        """Verifies the expected behavior."""
        connection = ProfessionalConnect.objects.create(
            professional=self.professional,
            description="Ian x Calendar Professional",
            invite_date=date(2026, 9, 15),
        )

        result = sync_professional_connect(connection)

        self.assertEqual(result["meeting"]["status"], "skipped")
        connection.refresh_from_db()
        self.assertEqual(connection.google_invite_event_id, "")
        mock_service.assert_not_called()

    @patch("app.services.google_calendar.build")
    @patch("app.services.google_calendar.get_google_credentials")
    def test_calendar_service_uses_shared_google_credentials(
        self,
        mock_credentials: Any,
        mock_build: Any,
    ) -> None:
        """Verifies the expected behavior."""
        credentials = MagicMock()
        mock_credentials.return_value = credentials

        service = get_calendar_service()

        self.assertEqual(service, mock_build.return_value)
        mock_build.assert_called_once_with("calendar", "v3", credentials=credentials)


class GoogleAuthTests(TestCase):
    def test_calendar_only_scope_is_detected_as_insufficient(self) -> None:
        """Verifies the expected behavior."""
        missing = _missing_scopes(["https://www.googleapis.com/auth/calendar"])

        self.assertEqual(missing, {"https://www.googleapis.com/auth/gmail.modify"})

    @patch("app.services.google_auth._authorize")
    @patch("app.services.google_auth.credential_paths")
    def test_calendar_only_token_reauthorizes_for_both_services(
        self,
        mock_paths: Any,
        mock_authorize: Any,
    ) -> None:
        """Verifies the expected behavior."""
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as directory:
            directory_path = Path(directory)
            credentials_path = directory_path / "credentials.json"
            token_path = directory_path / "token.json"
            credentials_path.write_text("{}", encoding="utf-8")
            token_path.write_text(
                json.dumps({"scopes": ["https://www.googleapis.com/auth/calendar"]}),
                encoding="utf-8",
            )
            credentials = MagicMock(valid=True)
            credentials.to_json.return_value = json.dumps({"scopes": SCOPES})
            mock_paths.return_value = credentials_path, token_path
            mock_authorize.return_value = credentials

            result = get_google_credentials()

        self.assertEqual(result, credentials)
        mock_authorize.assert_called_once_with(credentials_path)


class GmailServiceTests(TestCase):
    @patch("app.services.gmail.get_gmail_service")
    def test_search_returns_identifiers_and_next_page_token(self, mock_service: Any) -> None:
        """Verifies the expected behavior."""
        mock_service.return_value.users.return_value.messages.return_value.list.return_value.execute.return_value = {
            "messages": [{"id": "message-1", "threadId": "thread-1"}],
            "nextPageToken": "next-page",
        }

        result = search_emails("subject:application", max_results=10, page_token="page")

        self.assertEqual(
            result,
            {
                "messages": [{"message_id": "message-1", "thread_id": "thread-1"}],
                "next_page_token": "next-page",
            },
        )
        mock_service.return_value.users.return_value.messages.return_value.list.assert_called_once_with(
            userId="me",
            q="subject:application",
            maxResults=10,
            pageToken="page",
        )

    @patch("app.services.gmail.get_gmail_service")
    def test_get_email_parses_multipart_bodies_and_headers(self, mock_service: Any) -> None:
        """Verifies the expected behavior."""
        plain_text = "Hello from Gmail".encode()
        html_text = "<p>Hello from Gmail</p>".encode()
        mock_service.return_value.users.return_value.messages.return_value.get.return_value.execute.return_value = {
            "id": "message-1",
            "threadId": "thread-1",
            "labelIds": ["INBOX", "Label_1"],
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [
                    {"name": "Subject", "value": "Application update"},
                    {"name": "From", "value": "Recruiter <jobs@example.com>"},
                    {"name": "To", "value": "ian@example.com"},
                    {"name": "Cc", "value": "other@example.com"},
                    {"name": "Date", "value": "Tue, 7 Oct 2026 10:00:00 -0600"},
                ],
                "parts": [
                    {
                        "mimeType": "text/plain",
                        "body": {"data": "SGVsbG8gZnJvbSBHbWFpbA"},
                    },
                    {
                        "mimeType": "multipart/related",
                        "parts": [
                            {
                                "mimeType": "text/html",
                                "body": {"data": "PHA-SGVsbG8gZnJvbSBHbWFpbDwvcD4"},
                            },
                        ],
                    },
                    {
                        "mimeType": "text/plain",
                        "filename": "attachment.txt",
                        "body": {"data": "c2tpcCBtZQ"},
                    },
                ],
            },
        }

        parsed = get_email("message-1")

        self.assertEqual(parsed["message_id"], "message-1")
        self.assertEqual(parsed["thread_id"], "thread-1")
        self.assertEqual(parsed["subject"], "Application update")
        self.assertEqual(parsed["recipients"], "ian@example.com, other@example.com")
        self.assertEqual(parsed["date"], "Tue, 7 Oct 2026 10:00:00 -0600")
        self.assertEqual(parsed["plain_text_body"], plain_text.decode())
        self.assertEqual(parsed["html_body"], html_text.decode())
        self.assertEqual(parsed["label_ids"], ["INBOX", "Label_1"])

    @patch("app.services.gmail.get_gmail_service")
    def test_label_helpers_preserve_unrelated_labels(self, mock_service: Any) -> None:
        """Verifies the expected behavior."""
        service = mock_service.return_value
        service.users.return_value.labels.return_value.list.return_value.execute.return_value = {
            "labels": [{"id": "Label_Company", "name": "Career/Companies/Example"}]
        }

        label_id = get_or_create_label("Career/Companies/Example")
        apply_labels("message-1", [label_id, "Label_Type"])
        remove_labels("message-1", ["Label_Type"])

        self.assertEqual(label_id, "Label_Company")
        service.users.return_value.labels.return_value.create.assert_not_called()
        modify = service.users.return_value.messages.return_value.modify
        self.assertEqual(modify.call_count, 2)
        self.assertEqual(modify.call_args_list[0].kwargs["body"], {"addLabelIds": [label_id, "Label_Type"]})
        self.assertEqual(modify.call_args_list[1].kwargs["body"], {"removeLabelIds": ["Label_Type"]})

    @patch("app.services.gmail.get_gmail_service")
    def test_apply_labels_and_archive_removes_only_inbox(self, mock_service: Any) -> None:
        """Verifies the expected behavior."""
        apply_labels_and_archive("message-1", ["Label_Company", "Label_Type"])

        mock_service.return_value.users.return_value.messages.return_value.modify.assert_called_once_with(
            userId="me",
            id="message-1",
            body={
                "addLabelIds": ["Label_Company", "Label_Type"],
                "removeLabelIds": ["INBOX"],
            },
        )


class ApplicationEmailRefreshServiceTests(TestCase):
    @patch("app.services.application_emails.get_email")
    def test_refresh_updates_only_html_body(self, mock_get_email: Any) -> None:
        """Stores Gmail HTML without changing saved application-email metadata."""
        application = Application.objects.create(
            job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
        )
        application_email = ApplicationEmail.objects.create(
            application=application,
            gmail_message_id="message-1",
            gmail_thread_id="thread-1",
            email_type=ApplicationEmail.EmailType.INTERVIEW,
            sender="recruiter@example.com",
            subject="Interview request",
            body="Plain-text body",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        mock_get_email.return_value = {"html_body": "<p>Formatted body</p>"}

        refreshed = refresh_application_email_html(application_email)

        self.assertTrue(refreshed)
        mock_get_email.assert_called_once_with("message-1")
        application_email.refresh_from_db()
        self.assertEqual(application_email.html_body, "<p>Formatted body</p>")
        self.assertEqual(application_email.application_id, application.pk)
        self.assertEqual(application_email.email_type, ApplicationEmail.EmailType.INTERVIEW)
        self.assertEqual(application_email.body, "Plain-text body")

    @patch("app.services.application_emails.get_email")
    def test_refresh_leaves_record_unchanged_without_gmail_html(self, mock_get_email: Any) -> None:
        """Leaves the existing saved email untouched when Gmail has no HTML part."""
        application_email = ApplicationEmail.objects.create(
            application=Application.objects.create(
                job_posting=JobPosting.objects.create(title="Data Engineer", company_name="Example Co")
            ),
            gmail_message_id="message-1",
            sender="recruiter@example.com",
            subject="Update",
            body="Plain-text body",
            received_at=datetime(2026, 10, 1, tzinfo=UTC),
        )
        mock_get_email.return_value = {"html_body": ""}

        refreshed = refresh_application_email_html(application_email)

        self.assertFalse(refreshed)
        application_email.refresh_from_db()
        self.assertEqual(application_email.html_body, "")
        self.assertEqual(application_email.body, "Plain-text body")


class SkillPageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_skills_page_shows_add_delete_header_and_add_button(self) -> None:
        """Verifies the expected behavior."""
        Skill.objects.create(name="Python", type="Language")

        response = self.client.get(reverse("skills"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Resume")
        self.assertContains(response, "Delete")
        self.assertContains(response, "<th>Save</th>", html=False)
        self.assertContains(response, "Skill 1 of 1")
        self.assertContains(response, 'id="open-add-skill-modal"', html=False)
        self.assertContains(response, 'id="add-skill-modal"', html=False)
        self.assertContains(response, 'name="add_skill" value="1"', html=False)
        self.assertContains(response, 'name="delete_skill"', html=False)
        self.assertContains(response, 'name="new-resume_ready"', html=False)
        self.assertContains(response, 'name="form-0-resume_ready"', html=False)
        self.assertNotContains(response, ">New<", html=False)

    def test_skills_page_uses_arrow_navigation_labels(self) -> None:
        """Verifies the expected behavior."""
        Skill.objects.create(name="Alpha", type="Language")
        Skill.objects.create(name="Beta", type="Technology")

        response = self.client.get(reverse("skills"), {"page": 1})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Skill 1 of 2")
        self.assertContains(response, 'aria-label="Next skill"', html=False)
        self.assertContains(response, "&rarr;", html=False)
        self.assertNotContains(response, '">Next<', html=False)
        self.assertNotContains(response, '">Previous<', html=False)

    def test_search_skill_form_filters_table_by_skill_id_without_pagination(self) -> None:
        """Verifies the expected behavior."""
        python_skill = Skill.objects.create(name="Python", type="Language")
        sql_skill = Skill.objects.create(name="SQL", type="Technology")

        response = self.client.get(reverse("skills"), {"skill_id": sql_skill.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Search Skill")
        self.assertContains(response, f'name="skill_id" value="{sql_skill.pk}"', html=False)
        self.assertContains(response, 'list="skill-search-options"', html=False)
        self.assertContains(response, f'<option value="Python" data-skill-id="{python_skill.pk}"></option>', html=False)
        self.assertContains(response, f'<option value="SQL" data-skill-id="{sql_skill.pk}"></option>', html=False)
        self.assertContains(response, "SQL")
        self.assertNotContains(response, "Skill 1 of", html=False)
        self.assertNotContains(response, 'aria-label="Next skill"', html=False)

    def test_search_skill_options_are_alphabetized_by_name(self) -> None:
        """Verifies the expected behavior."""
        Skill.objects.create(name="Zulu", type="Technology")
        Skill.objects.create(name="Alpha", type="Language")
        Skill.objects.create(name="Mike", type="Domain")

        response = self.client.get(reverse("skills"))

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertLess(content.index('<option value="Alpha"'), content.index('<option value="Mike"'))
        self.assertLess(content.index('<option value="Mike"'), content.index('<option value="Zulu"'))

    def test_selected_skill_shows_roles_without_and_with_skill_in_side_by_side_tables(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        other_skill = Skill.objects.create(name="Python", type="Language")
        company = Company.objects.create(name="Example Company")
        role_without_skill = Role.objects.create(
            company=company,
            title="Analyst",
            start_date="2024-01-01",
        )
        role_with_skill = Role.objects.create(
            company=company,
            title="Engineer",
            start_date="2024-01-01",
        )
        role_with_other_skill = Role.objects.create(
            company=company,
            title="Manager",
            start_date="2024-01-01",
        )
        role_with_skill.skills.add(selected_skill)
        role_with_other_skill.skills.add(other_skill)

        response = self.client.get(reverse("skills"), {"skill_id": selected_skill.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [role.pk for role in response.context["roles_without_skill"]],
            [role_without_skill.pk, role_with_other_skill.pk],
        )
        self.assertEqual(
            [role.pk for role in response.context["roles_with_skill"]],
            [role_with_skill.pk],
        )
        self.assertContains(response, "Roles Without Skill")
        self.assertContains(response, "Roles With Skill")
        self.assertContains(response, "Analyst")
        self.assertContains(response, "Engineer")
        self.assertContains(response, "Manager")
        self.assertContains(response, 'data-assignment-group="roles"', html=False)
        self.assertContains(response, 'name="roles_with_skill"', html=False)
        self.assertContains(response, 'draggable="true"', html=False)
        self.assertNotContains(response, 'name="role_without_skill_')
        self.assertNotContains(response, 'name="role_with_skill_')
        self.assertContains(response, "Projects")

    def test_displayed_skill_is_used_for_role_tables_when_no_skill_is_selected(self) -> None:
        """Verifies the expected behavior."""
        displayed_skill = Skill.objects.create(name="Alpha", type="Technology")
        Skill.objects.create(name="Zulu", type="Language")
        company = Company.objects.create(name="Example Company")
        role_without_skill = Role.objects.create(
            company=company,
            title="Analyst",
            start_date="2024-01-01",
        )
        role_with_skill = Role.objects.create(
            company=company,
            title="Engineer",
            start_date="2024-01-01",
        )
        role_with_skill.skills.add(displayed_skill)

        response = self.client.get(reverse("skills"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [role.pk for role in response.context["roles_without_skill"]],
            [role_without_skill.pk],
        )
        self.assertEqual(
            [role.pk for role in response.context["roles_with_skill"]],
            [role_with_skill.pk],
        )
        self.assertContains(response, "Analyst")
        self.assertContains(response, "Engineer")

    def test_selected_skill_shows_projects_without_and_with_skill(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        other_skill = Skill.objects.create(name="Python", type="Language")
        project_without_skill = Project.objects.create(title="Alpha Project")
        project_with_skill = Project.objects.create(title="Beta Project")
        project_with_other_skill = Project.objects.create(title="Gamma Project")
        project_with_skill.skills.add(selected_skill)
        project_with_other_skill.skills.add(other_skill)

        response = self.client.get(reverse("skills"), {"skill_id": selected_skill.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [project.pk for project in response.context["projects_without_skill"]],
            [project_without_skill.pk, project_with_other_skill.pk],
        )
        self.assertEqual(
            [project.pk for project in response.context["projects_with_skill"]],
            [project_with_skill.pk],
        )
        self.assertContains(response, "Projects Without Skill")
        self.assertContains(response, "Projects With Skill")
        self.assertContains(response, "Alpha Project")
        self.assertContains(response, "Beta Project")
        self.assertContains(response, "Gamma Project")
        self.assertContains(response, 'data-assignment-group="projects"', html=False)
        self.assertContains(response, 'name="projects_with_skill"', html=False)
        self.assertNotContains(response, 'name="project_without_skill_')
        self.assertNotContains(response, 'name="project_with_skill_')

    def test_selected_skill_builds_a_platform_modal_for_each_platform_row(self) -> None:
        """Verifies each platform row has an in-page skills modal."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        platform_not_listed_true_false = Platform.objects.create(name="Alpha Platform")
        platform_not_listed_null_null = Platform.objects.create(name="Beta Platform")
        platform_listed = Platform.objects.create(name="Gamma Platform")
        platform_unavailable = Platform.objects.create(name="Delta Platform")
        platform_other_skill = Platform.objects.create(name="Epsilon Platform")
        other_skill = Skill.objects.create(name="Python", type="Language")

        PlatformSkill.objects.create(
            platform=platform_not_listed_true_false,
            skill=selected_skill,
            available=True,
            listed=False,
        )
        PlatformSkill.objects.create(
            platform=platform_not_listed_null_null,
            skill=selected_skill,
            available=None,
            listed=None,
        )
        PlatformSkill.objects.create(
            platform=platform_listed,
            skill=selected_skill,
            available=True,
            listed=True,
        )
        PlatformSkill.objects.create(
            platform=platform_unavailable,
            skill=selected_skill,
            available=False,
            listed=False,
        )
        PlatformSkill.objects.create(
            platform=platform_other_skill,
            skill=other_skill,
            available=True,
            listed=False,
        )

        response = self.client.get(reverse("skills"), {"skill_id": selected_skill.pk})

        self.assertEqual(response.status_code, 200)
        groups_by_platform_id = {
            group["platform"].pk: group
            for group in response.context["platform_skill_groups"]
        }
        self.assertEqual(
            [item.platform.pk for item in groups_by_platform_id[
                platform_not_listed_true_false.pk
            ]["skills_not_listed"]],
            [platform_not_listed_true_false.pk],
        )
        self.assertEqual(
            [item.platform.pk for item in groups_by_platform_id[platform_listed.pk][
                "skills_listed"
            ]],
            [platform_listed.pk],
        )
        self.assertContains(response, "Platforms")
        self.assertNotContains(response, "Available / Not Listed")
        self.assertNotContains(response, "Available / Listed")
        self.assertContains(response, "Alpha Platform")
        self.assertContains(response, "Beta Platform")
        self.assertContains(response, "Gamma Platform")
        self.assertContains(
            response,
            f'data-target="platform-skill-modal-{platform_listed.pk}"',
            html=False,
        )

    def test_displayed_skill_builds_platform_modals_when_no_skill_is_selected(self) -> None:
        """Verifies the displayed skill supplies the platform modal rows."""
        displayed_skill = Skill.objects.create(name="Alpha", type="Technology")
        Skill.objects.create(name="Zulu", type="Language")
        platform_not_listed = Platform.objects.create(name="Alpha Platform")
        platform_listed = Platform.objects.create(name="Beta Platform")

        PlatformSkill.objects.create(
            platform=platform_not_listed,
            skill=displayed_skill,
            available=True,
            listed=False,
        )
        PlatformSkill.objects.create(
            platform=platform_listed,
            skill=displayed_skill,
            available=True,
            listed=True,
        )

        response = self.client.get(reverse("skills"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [group["platform"].pk for group in response.context["platform_skill_groups"]],
            [platform_not_listed.pk, platform_listed.pk],
        )
        self.assertContains(response, "Alpha Platform")
        self.assertContains(response, "Beta Platform")

    def test_platform_skills_modal_shows_requested_skill_ordering(self) -> None:
        """Verifies the selected platform modal contains the expected lists."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology", rating=2)
        platform = Platform.objects.create(name="Target Platform")
        high_rating_not_listed = Skill.objects.create(name="Python", type="Language", rating=5)
        same_rating_not_listed_a = Skill.objects.create(name="AWS", type="Technology", rating=4)
        same_rating_not_listed_b = Skill.objects.create(name="Django", type="Technology", rating=4)
        listed_low = Skill.objects.create(name="Excel", type="Technology", rating=1)
        listed_high = Skill.objects.create(name="Bash", type="Language", rating=3)
        excluded_unavailable = Skill.objects.create(name="Cobol", type="Language", rating=5)

        PlatformSkill.objects.create(platform=platform, skill=selected_skill, available=True, listed=True)
        PlatformSkill.objects.create(platform=platform, skill=high_rating_not_listed, available=True, listed=False)
        PlatformSkill.objects.create(platform=platform, skill=same_rating_not_listed_a, available=None, listed=False)
        PlatformSkill.objects.create(platform=platform, skill=same_rating_not_listed_b, available=True, listed=None)
        PlatformSkill.objects.create(platform=platform, skill=listed_low, available=True, listed=True)
        PlatformSkill.objects.create(platform=platform, skill=listed_high, available=True, listed=True)
        PlatformSkill.objects.create(platform=platform, skill=excluded_unavailable, available=False, listed=False)

        response = self.client.get(
            reverse("skills"),
            {"skill_id": selected_skill.pk, "platform_id": platform.pk},
        )

        self.assertEqual(response.status_code, 200)
        group = response.context["platform_skill_groups"][0]
        self.assertEqual(
            [item.skill.pk for item in group["skills_not_listed"]],
            [
                high_rating_not_listed.pk,
                same_rating_not_listed_a.pk,
                same_rating_not_listed_b.pk,
            ],
        )
        self.assertEqual(
            [item.skill.pk for item in group["skills_listed"]],
            [
                listed_low.pk,
                selected_skill.pk,
                listed_high.pk,
            ],
        )
        self.assertContains(response, "Skills Not Listed")
        self.assertContains(response, "Skills Listed")
        self.assertContains(
            response,
            f'id="platform-skill-modal-{platform.pk}"',
            html=False,
        )
        self.assertNotContains(response, f'name="platform_skill_name_', html=False)
        self.assertContains(response, f"{high_rating_not_listed.name} ({high_rating_not_listed.rating})")
        self.assertContains(response, f"{same_rating_not_listed_a.name} ({same_rating_not_listed_a.rating})")
        self.assertContains(response, f"{same_rating_not_listed_b.name} ({same_rating_not_listed_b.rating})")
        self.assertContains(response, f"{listed_low.name} ({listed_low.rating})")
        self.assertContains(response, f"{selected_skill.name} ({selected_skill.rating})")
        self.assertContains(response, f"{listed_high.name} ({listed_high.rating})")
        self.assertContains(
            response,
            f'href="{reverse("skills")}?skill_id={high_rating_not_listed.pk}&platform_id={platform.pk}"',
            html=False,
        )
        self.assertContains(response, 'target="_blank"', html=False)
        self.assertNotContains(response, "<th>Swap</th>", html=False)
        self.assertContains(
            response,
            f'data-assignment-group="platform-skills-{platform.pk}"',
            html=False,
        )
        self.assertContains(response, 'draggable="true"', html=False)
        self.assertContains(
            response,
            f'name="listed_platform_skill_ids" value="{selected_skill.platformskill_set.get(platform=platform).pk}"',
            html=False,
        )
        self.assertNotContains(response, 'name="platform_skill_not_listed_', html=False)
        self.assertNotContains(response, 'name="platform_skill_listed_', html=False)
        self.assertNotContains(
            response,
            f'name="platform_skill_rating_{high_rating_not_listed.platformskill_set.get(platform=platform).pk}"',
            html=False,
        )
        self.assertContains(
            response,
            'style="background: #d9ead3;"',
            html=False,
        )

    def test_platforms_section_save_uses_dragged_destination_list(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology", rating=2)
        platform = Platform.objects.create(name="Target Platform")
        editable_skill = Skill.objects.create(name="Python", type="Language", rating=5)
        listed_skill = Skill.objects.create(name="Bash", type="Language", rating=3)
        editable_platform_skill = PlatformSkill.objects.create(
            platform=platform,
            skill=editable_skill,
            available=True,
            listed=False,
            updated=None,
        )
        listed_platform_skill = PlatformSkill.objects.create(
            platform=platform,
            skill=listed_skill,
            available=True,
            listed=True,
            updated=None,
        )
        untouched_platform_skill = PlatformSkill.objects.create(
            platform=platform,
            skill=selected_skill,
            available=True,
            listed=True,
            updated=None,
        )

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(selected_skill.pk),
                "form-0-name": selected_skill.name,
                "form-0-type": selected_skill.type,
                "form-0-rating": str(selected_skill.rating),
                "skill_id": str(selected_skill.pk),
                "platform_id": str(platform.pk),
                "save_platform_skills": "1",
                f"platform_skill_available_{editable_platform_skill.pk}": "false",
                f"platform_skill_available_{listed_platform_skill.pk}": "",
                f"platform_skill_available_{untouched_platform_skill.pk}": "true",
                "listed_platform_skill_ids": [
                    str(editable_platform_skill.pk),
                    str(untouched_platform_skill.pk),
                ],
            },
        )

        self.assertRedirects(
            response,
            f"{reverse('skills')}?skill_id={selected_skill.pk}&platform_id={platform.pk}",
        )
        editable_platform_skill.refresh_from_db()
        listed_platform_skill.refresh_from_db()
        untouched_platform_skill.refresh_from_db()
        self.assertEqual(editable_platform_skill.skill.name, "Python")
        self.assertEqual(editable_platform_skill.skill.rating, 5)
        self.assertFalse(editable_platform_skill.available)
        self.assertTrue(editable_platform_skill.listed)
        current_date = timezone.now().astimezone(ZoneInfo("America/Denver")).date()
        self.assertEqual(editable_platform_skill.updated, current_date)
        self.assertEqual(listed_platform_skill.skill.name, "Bash")
        self.assertEqual(listed_platform_skill.skill.rating, 3)
        self.assertIsNone(listed_platform_skill.available)
        self.assertFalse(listed_platform_skill.listed)
        self.assertEqual(listed_platform_skill.updated, current_date)
        self.assertTrue(untouched_platform_skill.listed)
        self.assertEqual(untouched_platform_skill.updated, current_date)

    def test_selected_skill_shows_platform_skill_formset_table_scoped_to_skill(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        other_skill = Skill.objects.create(name="Python", type="Language")
        alpha_platform = Platform.objects.create(name="Alpha Platform", url="https://alpha.example.com")
        beta_platform = Platform.objects.create(name="Beta Platform", url="https://beta.example.com")
        gamma_platform = Platform.objects.create(name="Gamma Platform")

        alpha_platform_skill = PlatformSkill.objects.create(
            platform=alpha_platform,
            skill=selected_skill,
            available=True,
            listed=False,
            updated=None,
        )
        beta_platform_skill = PlatformSkill.objects.create(
            platform=beta_platform,
            skill=selected_skill,
            available=False,
            listed=True,
            updated="2026-08-15",
        )
        PlatformSkill.objects.create(
            platform=gamma_platform,
            skill=other_skill,
            available=True,
            listed=True,
            updated="2026-08-16",
        )

        response = self.client.get(reverse("skills"), {"skill_id": selected_skill.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(
                response.context["selected_skill_platform_skill_formset"].queryset.values_list(
                    "pk",
                    flat=True,
                )
            ),
            [alpha_platform_skill.pk, beta_platform_skill.pk],
        )
        self.assertContains(response, "Platform Skills")
        self.assertContains(response, "Alpha Platform")
        self.assertContains(response, "Beta Platform")
        self.assertNotContains(response, "Gamma Platform")
        self.assertNotContains(response, "<th>Skill</th>", html=False)
        self.assertContains(
            response,
            'href="https://alpha.example.com"',
            html=False,
        )
        self.assertContains(
            response,
            'target="_blank"',
            html=False,
        )
        self.assertContains(
            response,
            'rel="noopener noreferrer"',
            html=False,
        )
        self.assertContains(
            response,
            'href="https://beta.example.com"',
            html=False,
        )
        self.assertContains(
            response,
            '<tr style="background: #f4cccc;">',
            html=False,
        )

    @patch("app.views.timezone.now")
    def test_selected_skill_platform_skill_formset_highlights_rows_by_updated_date(self, mock_now: Any) -> None:
        """Verifies the expected behavior."""
        mock_now.return_value = datetime(2026, 9, 4, 12, 0, tzinfo=UTC)
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        today_platform = Platform.objects.create(name="Today Platform", url="https://today.example.com")
        stale_platform = Platform.objects.create(name="Stale Platform", url="https://stale.example.com")
        recent_no_platform = Platform.objects.create(name="Recent No Platform")
        null_platform = Platform.objects.create(name="Null Platform", url="https://null.example.com")

        PlatformSkill.objects.create(
            platform=today_platform,
            skill=selected_skill,
            available=True,
            listed=True,
            updated="2026-09-04",
        )
        PlatformSkill.objects.create(
            platform=stale_platform,
            skill=selected_skill,
            available=True,
            listed=False,
            updated="2026-09-03",
        )
        PlatformSkill.objects.create(
            platform=recent_no_platform,
            skill=selected_skill,
            available=False,
            listed=False,
            updated="2026-09-03",
        )
        PlatformSkill.objects.create(
            platform=null_platform,
            skill=selected_skill,
            available=False,
            listed=False,
            updated=None,
        )

        response = self.client.get(reverse("skills"), {"skill_id": selected_skill.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<tr style="background: #d9ead3;">',
            html=False,
        )
        self.assertContains(
            response,
            '<tr style="background: #f4cccc;">',
            html=False,
            count=2,
        )
        self.assertContains(
            response,
            'name="selected-skill-platform-skills-0-available"',
            html=False,
        )
        self.assertContains(
            response,
            'name="selected-skill-platform-skills-0-listed"',
            html=False,
        )
        self.assertContains(
            response,
            'name="selected-skill-platform-skills-0-updated"',
            html=False,
        )
        html = response.content.decode()
        recent_no_index = html.index("Recent No Platform")
        recent_no_row = html[html.rfind("<tr", 0, recent_no_index):html.find("</tr>", recent_no_index)]
        self.assertNotIn("background: #f4cccc;", recent_no_row)

    @patch("app.views.timezone.now")
    def test_selected_feature_platform_features_only_mark_unavailable_rows_red_when_stale_or_null(self, mock_now: Any) -> None:
        """Verifies the expected behavior."""
        mock_now.return_value = datetime(2026, 9, 4, 12, 0, tzinfo=UTC)
        feature = Feature.objects.create(name="Billing")
        stale_yes_platform = Platform.objects.create(name="Stale Yes Platform")
        recent_no_platform = Platform.objects.create(name="Recent No Feature Platform")
        stale_no_platform = Platform.objects.create(name="Stale No Feature Platform")
        null_no_platform = Platform.objects.create(name="Null No Feature Platform")

        PlatformFeature.objects.create(
            platform=stale_yes_platform,
            feature=feature,
            available=True,
            updated="2026-09-03",
        )
        PlatformFeature.objects.create(
            platform=recent_no_platform,
            feature=feature,
            available=False,
            updated="2026-09-03",
        )
        PlatformFeature.objects.create(
            platform=stale_no_platform,
            feature=feature,
            available=False,
            updated="2025-09-04",
        )
        PlatformFeature.objects.create(
            platform=null_no_platform,
            feature=feature,
            available=False,
            updated=None,
        )

        response = self.client.get(reverse("features"), {"feature_id": feature.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<tr style="background: #f4cccc;">',
            html=False,
            count=3,
        )
        html = response.content.decode()
        recent_no_index = html.index("Recent No Feature Platform")
        recent_no_row = html[html.rfind("<tr", 0, recent_no_index):html.find("</tr>", recent_no_index)]
        self.assertNotIn("background: #f4cccc;", recent_no_row)

    def test_selected_skill_platform_skill_formset_save_updates_only_chosen_skill_rows(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        other_skill = Skill.objects.create(name="Python", type="Language")
        alpha_platform = Platform.objects.create(name="Alpha Platform")
        beta_platform = Platform.objects.create(name="Beta Platform")
        gamma_platform = Platform.objects.create(name="Gamma Platform")

        alpha_platform_skill = PlatformSkill.objects.create(
            platform=alpha_platform,
            skill=selected_skill,
            available=True,
            listed=False,
            updated=None,
        )
        beta_platform_skill = PlatformSkill.objects.create(
            platform=beta_platform,
            skill=selected_skill,
            available=False,
            listed=True,
            updated="2026-08-15",
        )
        other_platform_skill = PlatformSkill.objects.create(
            platform=gamma_platform,
            skill=other_skill,
            available=True,
            listed=True,
            updated="2026-08-16",
        )

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(selected_skill.pk),
                "form-0-name": selected_skill.name,
                "form-0-type": selected_skill.type,
                "form-0-rating": str(selected_skill.rating),
                "skill_id": str(selected_skill.pk),
                "page": "1",
                "selected-skill-platform-skills-TOTAL_FORMS": "2",
                "selected-skill-platform-skills-INITIAL_FORMS": "2",
                "selected-skill-platform-skills-MIN_NUM_FORMS": "0",
                "selected-skill-platform-skills-MAX_NUM_FORMS": "1000",
                "selected-skill-platform-skills-0-id": str(alpha_platform_skill.pk),
                "selected-skill-platform-skills-0-available": "false",
                "selected-skill-platform-skills-0-listed": "true",
                "selected-skill-platform-skills-0-updated": "2026-09-03",
                "selected-skill-platform-skills-1-id": str(beta_platform_skill.pk),
                "selected-skill-platform-skills-1-available": "",
                "selected-skill-platform-skills-1-listed": "",
                "selected-skill-platform-skills-1-updated": "",
                "save_selected_skill_platform_skills": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?skill_id={selected_skill.pk}")
        alpha_platform_skill.refresh_from_db()
        beta_platform_skill.refresh_from_db()
        other_platform_skill.refresh_from_db()
        self.assertFalse(alpha_platform_skill.available)
        self.assertTrue(alpha_platform_skill.listed)
        self.assertEqual(str(alpha_platform_skill.updated), "2026-09-03")
        self.assertIsNone(beta_platform_skill.available)
        self.assertIsNone(beta_platform_skill.listed)
        self.assertIsNone(beta_platform_skill.updated)
        self.assertTrue(other_platform_skill.available)
        self.assertTrue(other_platform_skill.listed)
        self.assertEqual(str(other_platform_skill.updated), "2026-08-16")

    def test_selected_skill_shows_courses_grouped_by_education(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        school_one = School.objects.create(name="School One")
        school_two = School.objects.create(name="School Two")
        education_one = Education.objects.create(
            school=school_one,
            degree="Bachelor of Science",
            field_of_study="Computer Science",
        )
        education_two = Education.objects.create(
            school=school_two,
            degree="Master of Science",
            field_of_study="Analytics",
        )
        course_without_skill = Course.objects.create(
            education=education_one,
            title="Algorithms",
            sort_order=1,
        )
        course_with_skill = Course.objects.create(
            education=education_one,
            title="Databases",
            sort_order=2,
        )
        other_education_course = Course.objects.create(
            education=education_two,
            title="Statistics",
            sort_order=1,
        )
        course_with_skill.skills.add(selected_skill)

        response = self.client.get(reverse("skills"), {"skill_id": selected_skill.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["course_groups"]), 2)
        first_group = next(
            group for group in response.context["course_groups"]
            if group["education"].pk == education_one.pk
        )
        second_group = next(
            group for group in response.context["course_groups"]
            if group["education"].pk == education_two.pk
        )
        self.assertEqual(
            [course.pk for course in first_group["courses_without_skill"]],
            [course_without_skill.pk],
        )
        self.assertEqual(
            [course.pk for course in first_group["courses_with_skill"]],
            [course_with_skill.pk],
        )
        self.assertEqual(
            [course.pk for course in second_group["courses_without_skill"]],
            [other_education_course.pk],
        )
        self.assertEqual(
            [course.pk for course in second_group["courses_with_skill"]],
            [],
        )
        self.assertContains(response, "Courses")
        self.assertContains(response, "Courses Without Skill")
        self.assertContains(response, "Courses With Skill")
        self.assertContains(response, "School One | Bachelor of Science | Computer Science")
        self.assertContains(response, "School Two | Master of Science | Analytics")
        self.assertContains(response, f'name="save_courses" value="{education_one.pk}"', html=False)
        self.assertContains(response, f'name="save_courses" value="{education_two.pk}"', html=False)
        self.assertContains(response, "Algorithms")
        self.assertContains(response, "Databases")
        self.assertContains(response, "Statistics")
        self.assertContains(response, 'data-assignment-group="courses-', html=False)
        self.assertContains(response, 'name="courses_with_skill"', html=False)
        self.assertNotContains(response, 'name="course_without_skill_')
        self.assertNotContains(response, 'name="course_with_skill_')

    def test_saving_roles_uses_the_dragged_destination_list(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        company = Company.objects.create(name="Example Company")
        role_without_skill = Role.objects.create(
            company=company,
            title="Analyst",
            start_date="2024-01-01",
        )
        role_with_skill = Role.objects.create(
            company=company,
            title="Engineer",
            start_date="2024-01-01",
        )
        role_with_skill.skills.add(selected_skill)

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(selected_skill.pk),
                "form-0-name": selected_skill.name,
                "form-0-type": selected_skill.type,
                "form-0-rating": str(selected_skill.rating),
                "skill_id": str(selected_skill.pk),
                "page": "1",
                "save_roles": "1",
                "roles_with_skill": str(role_without_skill.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?skill_id={selected_skill.pk}")
        self.assertTrue(role_without_skill.skills.filter(pk=selected_skill.pk).exists())
        self.assertFalse(role_with_skill.skills.filter(pk=selected_skill.pk).exists())

    def test_saving_roles_uses_displayed_skill_when_no_selected_skill_is_provided(self) -> None:
        """Verifies the expected behavior."""
        displayed_skill = Skill.objects.create(name="Alpha", type="Technology")
        Skill.objects.create(name="Zulu", type="Language")
        company = Company.objects.create(name="Example Company")
        role_without_skill = Role.objects.create(
            company=company,
            title="Analyst",
            start_date="2024-01-01",
        )
        role_with_skill = Role.objects.create(
            company=company,
            title="Engineer",
            start_date="2024-01-01",
        )
        role_with_skill.skills.add(displayed_skill)

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(displayed_skill.pk),
                "form-0-name": displayed_skill.name,
                "form-0-type": displayed_skill.type,
                "form-0-rating": str(displayed_skill.rating),
                "page": "1",
                "save_roles": "1",
                "roles_with_skill": str(role_without_skill.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?page=1")
        self.assertTrue(role_without_skill.skills.filter(pk=displayed_skill.pk).exists())
        self.assertFalse(role_with_skill.skills.filter(pk=displayed_skill.pk).exists())

    def test_saving_projects_uses_the_dragged_destination_list(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        project_without_skill = Project.objects.create(title="Alpha Project")
        project_with_skill = Project.objects.create(title="Beta Project")
        project_with_skill.skills.add(selected_skill)

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(selected_skill.pk),
                "form-0-name": selected_skill.name,
                "form-0-type": selected_skill.type,
                "form-0-rating": str(selected_skill.rating),
                "skill_id": str(selected_skill.pk),
                "page": "1",
                "save_projects": "1",
                "projects_with_skill": str(project_without_skill.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?skill_id={selected_skill.pk}")
        self.assertTrue(project_without_skill.skills.filter(pk=selected_skill.pk).exists())
        self.assertFalse(project_with_skill.skills.filter(pk=selected_skill.pk).exists())

    def test_saving_courses_uses_the_dragged_destination_list(self) -> None:
        """Verifies the expected behavior."""
        selected_skill = Skill.objects.create(name="SQL", type="Technology")
        school = School.objects.create(name="School One")
        education = Education.objects.create(
            school=school,
            degree="Bachelor of Science",
            field_of_study="Computer Science",
        )
        course_without_skill = Course.objects.create(
            education=education,
            title="Algorithms",
        )
        course_with_skill = Course.objects.create(
            education=education,
            title="Databases",
        )
        course_with_skill.skills.add(selected_skill)

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(selected_skill.pk),
                "form-0-name": selected_skill.name,
                "form-0-type": selected_skill.type,
                "form-0-rating": str(selected_skill.rating),
                "skill_id": str(selected_skill.pk),
                "page": "1",
                "save_courses": str(education.pk),
                "courses_with_skill": str(course_without_skill.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?skill_id={selected_skill.pk}")
        self.assertTrue(course_without_skill.skills.filter(pk=selected_skill.pk).exists())
        self.assertFalse(course_with_skill.skills.filter(pk=selected_skill.pk).exists())

    def test_add_skill_button_creates_skill_and_redirects(self) -> None:
        """Verifies the expected behavior."""
        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "0",
                "form-INITIAL_FORMS": "0",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "new-name": "Python",
                "new-type": "Language",
                "new-rating": "5",
                "new-resume_ready": "on",
                "add_skill": "1",
            },
        )

        created_skill = Skill.objects.get(name="Python")
        self.assertRedirects(response, f"{reverse('skills')}?skill_id={created_skill.pk}")
        self.assertEqual(created_skill.type, "Language")
        self.assertEqual(created_skill.rating, 5)
        self.assertTrue(created_skill.resume_ready)
        self.assertIsNone(created_skill.updated)

    def test_add_skill_with_invalid_name_returns_error_on_page(self) -> None:
        """Verifies the expected behavior."""
        existing_skill = Skill.objects.create(name="Existing Skill", type="Technology")

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(existing_skill.pk),
                "form-0-name": existing_skill.name,
                "form-0-type": existing_skill.type,
                "form-0-rating": str(existing_skill.rating),
                "form-0-updated": "",
                "page": "1",
                "new-name": "   ",
                "new-type": "Language",
                "new-rating": "3",
                "new-updated": "",
                "add_skill": "1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Invalid Name")
        self.assertNotContains(
            response,
            'id="add-skill-modal" class="skill-add-modal" role="dialog" aria-modal="true" aria-labelledby="add-skill-modal-title" hidden',
            html=False,
        )
        self.assertEqual(Skill.objects.filter(name="Existing Skill").count(), 1)
        self.assertEqual(Skill.objects.count(), 1)

    def test_delete_skill_button_removes_existing_skill(self) -> None:
        """Verifies the expected behavior."""
        existing_skill = Skill.objects.create(name="Existing Skill", type="Technology")

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(existing_skill.pk),
                "form-0-name": existing_skill.name,
                "form-0-type": existing_skill.type,
                "form-0-rating": str(existing_skill.rating),
                "form-0-updated": "",
                "page": "1",
                "skill_id": str(existing_skill.pk),
                "delete_skill": str(existing_skill.pk),
            },
        )

        self.assertRedirects(response, reverse("skills"))
        self.assertFalse(Skill.objects.filter(pk=existing_skill.pk).exists())

    def test_save_button_does_not_add_top_row_skill_and_sets_updated_on_existing_skill(self) -> None:
        """Verifies the expected behavior."""
        existing_skill = Skill.objects.create(name="Existing Skill", type="Technology")

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(existing_skill.pk),
                "form-0-name": "Edited Skill",
                "form-0-type": "Domain",
                "form-0-rating": "4",
                "form-0-resume_ready": "on",
                "page": "1",
                "new-name": "Should Not Be Added",
                "new-type": "Language",
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?page=1")
        existing_skill.refresh_from_db()
        self.assertEqual(existing_skill.name, "Edited Skill")
        self.assertEqual(existing_skill.type, "Domain")
        self.assertEqual(existing_skill.rating, 4)
        self.assertTrue(existing_skill.resume_ready)
        self.assertEqual(str(existing_skill.updated), "2026-09-04")
        self.assertFalse(Skill.objects.filter(name="Should Not Be Added").exists())

    def test_save_button_sets_updated_on_unchanged_existing_skill(self) -> None:
        """Verifies the expected behavior."""
        existing_skill = Skill.objects.create(
            name="Existing Skill",
            type="Technology",
            updated=None,
        )

        response = self.client.post(
            reverse("skills"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(existing_skill.pk),
                "form-0-name": existing_skill.name,
                "form-0-type": existing_skill.type,
                "form-0-rating": str(existing_skill.rating),
                "form-0-resume_ready": "on",
                "page": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('skills')}?page=1")
        existing_skill.refresh_from_db()
        self.assertEqual(str(existing_skill.updated), "2026-09-04")


class FeaturePageTests(TestCase):
    def setUp(self) -> None:
        """Executes this callable."""
        administrator = get_user_model().objects.create_user(
            username=settings.CAREER_ADMIN_USERNAME,
            password="test-password",
        )
        self.client.force_login(administrator)

    def test_features_page_shows_single_existing_feature_row_with_pagination_and_search(self) -> None:
        """Verifies the expected behavior."""
        first_feature = Feature.objects.create(
            name="Auth",
            updated="2026-09-01",
            wait=timedelta(days=10),
        )
        second_feature = Feature.objects.create(
            name="Billing",
            updated="2026-09-01",
            wait=timedelta(days=1),
        )
        third_feature = Feature.objects.create(name="Catalog")

        response = self.client.get(reverse("features"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<title>Features</title>", html=False)
        self.assertContains(response, f'href="{reverse("features")}"', html=False)
        self.assertContains(response, "<h1>Features</h1>", html=False)
        self.assertContains(response, "Due Date")
        self.assertContains(response, "Add/Delete")
        self.assertContains(response, "<th>Save</th>", html=False)
        self.assertContains(response, "Search Feature")
        self.assertContains(response, 'id="open-add-feature-modal"', html=False)
        self.assertContains(response, 'id="add-feature-modal"', html=False)
        self.assertContains(response, "Create Feature")
        self.assertContains(response, 'name="new-name"', html=False)
        self.assertContains(response, 'autocomplete="new-password"', html=False)
        self.assertContains(response, 'data-dashlane-ignore="true"', html=False)
        self.assertContains(response, 'data-dashlane-autofill="false"', html=False)
        self.assertContains(response, 'data-dashlane-disabled-on-field="true"', html=False)
        self.assertContains(response, 'name="add_feature" value="1"', html=False)
        self.assertContains(response, f'name="delete_feature" value="{second_feature.pk}"', html=False)
        self.assertNotContains(response, f'name="delete_feature" value="{first_feature.pk}"', html=False)
        self.assertNotContains(response, f'name="delete_feature" value="{third_feature.pk}"', html=False)
        self.assertContains(response, 'name="form-0-name"', html=False)
        self.assertContains(response, 'name="form-0-wait_0"', html=False)
        self.assertContains(response, 'name="form-0-wait_1"', html=False)
        self.assertContains(response, 'name="form-0-wait_2"', html=False)
        self.assertContains(response, 'name="form-0-updated"', html=False)
        self.assertContains(response, 'name="new-name"', html=False)
        self.assertContains(response, 'name="new-wait_0"', html=False)
        self.assertContains(response, 'name="new-wait_1"', html=False)
        self.assertContains(response, 'name="new-wait_2"', html=False)
        self.assertContains(response, 'name="new-updated"', html=False)
        self.assertContains(response, 'name="feature_id" value=""', html=False)
        self.assertContains(response, 'list="feature-search-options"', html=False)
        self.assertContains(response, f'<option value="Billing" data-feature-id="{second_feature.pk}"></option>', html=False)
        self.assertContains(response, "placeholder=\"Months\"", html=False)
        self.assertContains(response, "placeholder=\"Weeks\"", html=False)
        self.assertContains(response, "placeholder=\"Days\"", html=False)
        self.assertContains(response, "Months")
        self.assertContains(response, "Weeks")
        self.assertContains(response, "Days")
        self.assertContains(response, 'id="%s" style="background: #f4cccc;"' % second_feature.pk, html=False)
        self.assertContains(response, "2026-09-02")
        self.assertNotContains(response, "2026-09-11")
        self.assertContains(response, ">Save</button>", html=False)
        self.assertContains(response, "Feature 1 of 3")
        self.assertContains(response, 'aria-label="Next feature"', html=False)
        self.assertContains(response, "&rarr;", html=False)
        self.assertNotContains(response, 'aria-label="Previous feature"', html=False)
        self.assertEqual(
            [form.instance.pk for form in response.context["formset"].forms],
            [second_feature.pk],
        )
        self.assertEqual(response.context["feature_page_obj"].number, 1)

    def test_features_page_paginates_to_next_feature(self) -> None:
        """Verifies the expected behavior."""
        first_feature = Feature.objects.create(
            name="Auth",
            updated="2026-09-01",
            wait=timedelta(days=10),
        )
        second_feature = Feature.objects.create(
            name="Billing",
            updated="2026-09-01",
            wait=timedelta(days=1),
        )

        response = self.client.get(reverse("features"), {"page": 2})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'name="delete_feature" value="{first_feature.pk}"', html=False)
        self.assertNotContains(response, f'name="delete_feature" value="{second_feature.pk}"', html=False)
        self.assertContains(response, "Feature 2 of 2")
        self.assertContains(response, 'aria-label="Previous feature"', html=False)
        self.assertNotContains(response, 'aria-label="Next feature"', html=False)
        self.assertEqual([form.instance.pk for form in response.context["formset"].forms], [first_feature.pk])

    @patch("app.views.timezone.now")
    def test_features_page_marks_row_red_when_due_date_is_today(self, mock_now: Any) -> None:
        """Verifies the expected behavior."""
        mock_now.return_value = datetime(2026, 9, 4, 12, 0, tzinfo=UTC)
        feature = Feature.objects.create(
            name="Billing",
            updated="2026-09-03",
            wait=timedelta(days=1),
        )

        response = self.client.get(reverse("features"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'id="{feature.pk}" style="background: #f4cccc;"',
            html=False,
        )
        self.assertContains(response, "2026-09-04")

    def test_search_feature_form_filters_table_by_feature_id_without_pagination(self) -> None:
        """Verifies the expected behavior."""
        first_feature = Feature.objects.create(name="Auth")
        second_feature = Feature.objects.create(name="Billing")

        response = self.client.get(reverse("features"), {"feature_id": second_feature.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Search Feature")
        self.assertContains(response, f'name="feature_id" value="{second_feature.pk}"', html=False)
        self.assertContains(response, f'<option value="Auth" data-feature-id="{first_feature.pk}"></option>', html=False)
        self.assertContains(response, f'<option value="Billing" data-feature-id="{second_feature.pk}"></option>', html=False)
        self.assertContains(response, f'name="delete_feature" value="{second_feature.pk}"', html=False)
        self.assertNotContains(response, f'name="delete_feature" value="{first_feature.pk}"', html=False)
        self.assertNotContains(response, "Feature 1 of", html=False)
        self.assertNotContains(response, 'aria-label="Next feature"', html=False)

    def test_selected_feature_displays_and_saves_notes(self) -> None:
        """Verifies notes are scoped to and editable for the selected feature."""
        feature = Feature.objects.create(name="Billing", notes="Existing notes")

        response = self.client.get(reverse("features"), {"feature_id": feature.pk})

        self.assertContains(
            response,
            '<h2 style="margin: 0;">Notes</h2>',
            html=False,
        )
        self.assertContains(
            response,
            'data-target="feature-notes-section-body">Show</button>',
            html=False,
        )
        self.assertContains(
            response,
            'id="feature-notes-section-body" class="hidden"',
            html=False,
        )
        self.assertContains(response, 'name="feature-notes-notes"', html=False)
        self.assertContains(response, "Existing notes")
        self.assertContains(
            response,
            'name="save_feature_notes" value="1"',
            html=False,
        )

        save_response = self.client.post(
            reverse("features"),
            {
                "feature_id": feature.pk,
                "feature-notes-notes": "Updated notes",
                "save_feature_notes": "1",
            },
        )
        self.assertRedirects(
            save_response,
            f"{reverse('features')}?feature_id={feature.pk}",
        )
        feature.refresh_from_db()
        self.assertEqual(feature.notes, "Updated notes")

    def test_selected_feature_shows_links_section_scoped_to_feature(self) -> None:
        """Verifies the expected behavior."""
        first_feature = Feature.objects.create(name="Auth")
        second_feature = Feature.objects.create(name="Billing")
        first_link = FeatureLink.objects.create(feature=first_feature, url="https://auth.example.com")
        second_link = FeatureLink.objects.create(feature=second_feature, url="https://billing.example.com")

        response = self.client.get(reverse("features"), {"feature_id": second_feature.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h2 style="margin: 0;">Links</h2>', html=False)
        self.assertContains(
            response,
            '<button type="button" class="feature-toggle-button" data-target="feature-links-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, '<div id="feature-links-section-body" class="hidden">', html=False)
        self.assertContains(response, 'name="feature-links-TOTAL_FORMS" value="1"', html=False)
        self.assertContains(response, 'name="new-link-url"', html=False)
        self.assertContains(response, 'name="add_feature_link" value="1"', html=False)
        self.assertContains(response, f'name="delete_feature_link" value="{second_link.pk}"', html=False)
        self.assertNotContains(response, f'name="delete_feature_link" value="{first_link.pk}"', html=False)
        self.assertContains(response, 'name="feature-links-0-url"', html=False)
        self.assertContains(
            response,
            '<a href="https://billing.example.com" target="_blank" rel="noopener noreferrer">https://billing.example.com</a>',
            html=False,
        )
        self.assertContains(response, 'value="https://billing.example.com"', html=False)
        self.assertNotContains(response, 'value="https://auth.example.com"', html=False)
        self.assertEqual(
            [form.instance.pk for form in response.context["feature_link_formset"].forms],
            [second_link.pk],
        )

    def test_selected_feature_shows_platforms_section_scoped_to_feature(self) -> None:
        """Verifies the expected behavior."""
        first_feature = Feature.objects.create(name="Auth")
        second_feature = Feature.objects.create(name="Billing")
        first_platform = Platform.objects.create(name="Alpha", url="https://alpha.example.com")
        second_platform = Platform.objects.create(name="Beta")
        first_platform_feature = PlatformFeature.objects.create(
            platform=first_platform,
            feature=first_feature,
            available=True,
            updated="2026-09-02",
        )
        second_platform_feature = PlatformFeature.objects.create(
            platform=second_platform,
            feature=second_feature,
            available=False,
            updated="2026-09-04",
        )

        response = self.client.get(reverse("features"), {"feature_id": second_feature.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h2 style="margin: 0;">Platforms</h2>', html=False)
        self.assertContains(
            response,
            '<button type="button" class="feature-toggle-button" data-target="feature-platforms-section-body">Show</button>',
            html=False,
        )
        self.assertContains(response, '<div id="feature-platforms-section-body" class="hidden">', html=False)
        self.assertContains(response, '<h3 style="margin: 0;">Platform Features</h3>', html=False)
        self.assertContains(
            response,
            'name="selected-feature-platform-features-TOTAL_FORMS" value="1"',
            html=False,
        )
        self.assertContains(
            response,
            'name="save_selected_feature_platform_features" value="1"',
            html=False,
        )
        self.assertContains(
            response,
            '<tr style="background: #d9ead3;">',
            html=False,
        )
        self.assertNotContains(response, "Alpha", html=False)
        self.assertContains(response, "Beta")
        self.assertContains(response, 'name="selected-feature-platform-features-0-available"', html=False)
        self.assertContains(response, 'name="selected-feature-platform-features-0-updated"', html=False)
        self.assertNotContains(
            response,
            f'value="{first_platform_feature.pk}"',
            html=False,
        )
        self.assertEqual(
            [form.instance.pk for form in response.context["selected_feature_platform_feature_formset"].forms],
            [second_platform_feature.pk],
        )

    def test_links_section_uses_displayed_feature_when_feature_id_is_not_set(self) -> None:
        """Verifies the expected behavior."""
        first_feature = Feature.objects.create(
            name="Auth",
            updated="2026-09-01",
            wait=timedelta(days=10),
        )
        displayed_feature = Feature.objects.create(
            name="Billing",
            updated="2026-09-01",
            wait=timedelta(days=1),
        )
        FeatureLink.objects.create(feature=first_feature, url="https://auth.example.com")
        displayed_link = FeatureLink.objects.create(
            feature=displayed_feature,
            url="https://billing.example.com",
        )

        response = self.client.get(reverse("features"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h2 style="margin: 0;">Links</h2>', html=False)
        self.assertContains(response, '<div id="feature-links-section-body" class="hidden">', html=False)
        self.assertContains(response, f'name="delete_feature_link" value="{displayed_link.pk}"', html=False)
        self.assertNotContains(response, 'value="https://auth.example.com"', html=False)
        self.assertContains(
            response,
            '<a href="https://billing.example.com" target="_blank" rel="noopener noreferrer">https://billing.example.com</a>',
            html=False,
        )
        self.assertEqual(response.context["displayed_feature"].pk, displayed_feature.pk)
        self.assertEqual(
            [form.instance.pk for form in response.context["feature_link_formset"].forms],
            [displayed_link.pk],
        )

    def test_links_section_resolves_relative_link_text_from_base_url(self) -> None:
        """Verifies the expected behavior."""
        feature = Feature.objects.create(name="Billing")
        relative_link = FeatureLink.objects.create(feature=feature, url="docs/guide")

        response = self.client.get(reverse("features"), {"feature_id": feature.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<a href="http://testserver/docs/guide" target="_blank" rel="noopener noreferrer">docs/guide</a>',
            html=False,
        )
        self.assertEqual(
            response.context["feature_link_formset"].forms[0].instance.resolved_url,
            "http://testserver/docs/guide",
        )
        self.assertEqual(response.context["feature_link_formset"].forms[0].instance.pk, relative_link.pk)

    def test_due_date_uses_calendar_month_addition(self) -> None:
        """Verifies the expected behavior."""
        feature = Feature.objects.create(
            name="Addresses",
            updated="2026-03-04",
            wait=timedelta(days=180),
        )

        response = self.client.get(reverse("features"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2026-09-04")
        self.assertNotContains(response, "2026-08-31")
        feature_form = next(
            form for form in response.context["formset"].forms if form.instance.pk == feature.pk
        )
        self.assertEqual(str(feature_form.instance.due_date), "2026-09-04")

    def test_add_feature_button_creates_feature_and_redirects(self) -> None:
        """Verifies the expected behavior."""
        first_platform = Platform.objects.create(name="Alpha Platform")
        second_platform = Platform.objects.create(name="Beta Platform")

        response = self.client.post(
            reverse("features"),
            data={
                "form-TOTAL_FORMS": "0",
                "form-INITIAL_FORMS": "0",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "new-name": "Search",
                "new-wait_0": "0",
                "new-wait_1": "2",
                "new-wait_2": "1",
                "new-updated": "2026-09-03",
                "add_feature": "1",
            },
        )

        created_feature = Feature.objects.get(name="Search")
        self.assertRedirects(
            response,
            f"{reverse('features')}?feature_id={created_feature.pk}",
            fetch_redirect_response=False,
        )
        self.assertEqual(str(created_feature.wait), "15 days, 0:00:00")
        self.assertEqual(str(created_feature.updated), "2026-09-03")
        self.assertEqual(
            set(
                PlatformFeature.objects.filter(feature=created_feature).values_list(
                    "platform_id",
                    flat=True,
                )
            ),
            {first_platform.pk, second_platform.pk},
        )

    def test_add_feature_link_button_creates_link_for_selected_feature(self) -> None:
        """Verifies the expected behavior."""
        selected_feature = Feature.objects.create(name="Billing")
        other_feature = Feature.objects.create(name="Auth")

        response = self.client.post(
            reverse("features"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "feature-links-TOTAL_FORMS": "0",
                "feature-links-INITIAL_FORMS": "0",
                "feature-links-MIN_NUM_FORMS": "0",
                "feature-links-MAX_NUM_FORMS": "1000",
                "page": "1",
                "feature_id": str(selected_feature.pk),
                "form-0-id": str(selected_feature.pk),
                "form-0-name": selected_feature.name,
                "form-0-wait_0": "",
                "form-0-wait_1": "",
                "form-0-wait_2": "",
                "form-0-updated": "",
                "new-link-url": "https://billing.example.com",
                "add_feature_link": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('features')}?feature_id={selected_feature.pk}")
        self.assertTrue(
            FeatureLink.objects.filter(
                feature=selected_feature,
                url="https://billing.example.com",
            ).exists()
        )
        self.assertFalse(
            FeatureLink.objects.filter(
                feature=other_feature,
                url="https://billing.example.com",
            ).exists()
        )

    def test_delete_feature_button_removes_existing_feature(self) -> None:
        """Verifies the expected behavior."""
        existing_feature = Feature.objects.create(name="Search")

        response = self.client.post(
            reverse("features"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "feature_id": "",
                "form-0-id": str(existing_feature.pk),
                "form-0-name": existing_feature.name,
                "form-0-wait_0": "",
                "form-0-wait_1": "",
                "form-0-wait_2": "",
                "form-0-updated": "",
                "delete_feature": str(existing_feature.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('features')}?page=1")
        self.assertFalse(Feature.objects.filter(pk=existing_feature.pk).exists())

    def test_delete_feature_link_button_removes_existing_link(self) -> None:
        """Verifies the expected behavior."""
        selected_feature = Feature.objects.create(name="Billing")
        existing_link = FeatureLink.objects.create(
            feature=selected_feature,
            url="https://billing.example.com",
        )

        response = self.client.post(
            reverse("features"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "feature-links-TOTAL_FORMS": "1",
                "feature-links-INITIAL_FORMS": "1",
                "feature-links-MIN_NUM_FORMS": "0",
                "feature-links-MAX_NUM_FORMS": "1000",
                "page": "1",
                "feature_id": str(selected_feature.pk),
                "form-0-id": str(selected_feature.pk),
                "form-0-name": selected_feature.name,
                "form-0-wait_0": "",
                "form-0-wait_1": "",
                "form-0-wait_2": "",
                "form-0-updated": "",
                "feature-links-0-id": str(existing_link.pk),
                "feature-links-0-url": existing_link.url,
                "delete_feature_link": str(existing_link.pk),
            },
        )

        self.assertRedirects(response, f"{reverse('features')}?feature_id={selected_feature.pk}")
        self.assertFalse(FeatureLink.objects.filter(pk=existing_link.pk).exists())

    def test_save_platforms_button_updates_existing_platform_features(self) -> None:
        """Verifies the expected behavior."""
        selected_feature = Feature.objects.create(name="Billing")
        platform = Platform.objects.create(name="Alpha")
        platform_feature = PlatformFeature.objects.create(
            platform=platform,
            feature=selected_feature,
            available=None,
            updated=None,
        )

        response = self.client.post(
            reverse("features"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "feature-links-TOTAL_FORMS": "0",
                "feature-links-INITIAL_FORMS": "0",
                "feature-links-MIN_NUM_FORMS": "0",
                "feature-links-MAX_NUM_FORMS": "1000",
                "selected-feature-platform-features-TOTAL_FORMS": "1",
                "selected-feature-platform-features-INITIAL_FORMS": "1",
                "selected-feature-platform-features-MIN_NUM_FORMS": "0",
                "selected-feature-platform-features-MAX_NUM_FORMS": "1000",
                "page": "1",
                "feature_id": str(selected_feature.pk),
                "form-0-id": str(selected_feature.pk),
                "form-0-name": selected_feature.name,
                "form-0-wait_0": "",
                "form-0-wait_1": "",
                "form-0-wait_2": "",
                "form-0-updated": "",
                "selected-feature-platform-features-0-id": str(platform_feature.pk),
                "selected-feature-platform-features-0-available": "true",
                "selected-feature-platform-features-0-updated": "2026-09-04",
                "save_selected_feature_platform_features": "1",
            },
        )

        self.assertRedirects(response, f"{reverse('features')}?feature_id={selected_feature.pk}")
        platform_feature.refresh_from_db()
        self.assertTrue(platform_feature.available)
        self.assertEqual(str(platform_feature.updated), "2026-09-04")

    def test_save_button_updates_existing_features(self) -> None:
        """Verifies the expected behavior."""
        existing_feature = Feature.objects.create(name="Search")

        response = self.client.post(
            reverse("features"),
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "page": "1",
                "feature_id": "",
                "form-0-id": str(existing_feature.pk),
                "form-0-name": "Search Updated",
                "form-0-wait_0": "1",
                "form-0-wait_1": "0",
                "form-0-wait_2": "2",
                "form-0-updated": "2026-09-03",
            },
        )

        self.assertRedirects(response, f"{reverse('features')}?page=1")
        existing_feature.refresh_from_db()
        self.assertEqual(existing_feature.name, "Search Updated")
        self.assertEqual(str(existing_feature.wait), "32 days, 0:00:00")
        self.assertEqual(str(existing_feature.updated), "2026-09-03")
