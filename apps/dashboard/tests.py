from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings


@override_settings(STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class DashboardTests(SimpleTestCase):
    def test_disease_prevalence_link_opens_in_new_tab(self):
        html = render_to_string("dashboard/index.html", {
            "monthly_submission_chart": "{}", "project_access_chart": "{}",
            "submission_project_chart": "{}",
        })
        self.assertIn('href="https://w8.ooda.work" target="_blank" rel="noopener noreferrer"', html)
        self.assertIn('class="bx bx-line-chart"', html)
        self.assertIn("Disease Prevalence", html)
        self.assertLess(html.index("Disease Prevalence"), html.index('xl:grid-cols-4'))

    def test_dashboard_shows_charts_without_attached_reference_image(self):
        html = render_to_string("dashboard/index.html", {
            "monthly_submission_chart": "{}", "project_access_chart": "{}",
            "submission_project_chart": "{}",
        })
        self.assertNotIn('id="reference-results"', html)
        self.assertNotIn("sero-prevalence-by-district.jpeg", html)
        self.assertIn('id="monthly_submission_chart"', html)
        self.assertIn('id="project_access_chart"', html)
        self.assertIn('id="submission_project_chart"', html)
