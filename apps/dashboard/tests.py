from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from .views import DashboardView


@override_settings(STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class DashboardTests(SimpleTestCase):
    def setUp(self):
        self.context = {
            **DashboardView.extra_context,
            "monthly_submission_chart": "{}", "project_access_chart": "{}",
            "submission_project_chart": "{}",
        }

    def test_disease_prevalence_link_opens_in_new_tab(self):
        html = render_to_string("dashboard/index.html", self.context)
        self.assertIn('href="https://atlas.ohepp-afyadata.org/" target="_blank" rel="noopener noreferrer"', html)
        self.assertIn('class="bx bx-line-chart"', html)
        self.assertIn("Disease Prevalence", html)
        self.assertLess(html.index("Disease Prevalence"), html.index('xl:grid-cols-4'))
        title_bar = html.split('data-page-title-bar>', 1)[1].split('</div>', 1)[0]
        self.assertIn("Disease Prevalence", title_bar)
        self.assertLess(title_bar.index('<h1'), title_bar.index("Disease Prevalence"))
        self.assertIn('flex items-center justify-between gap-3', html)
        self.assertEqual(html.count('href="https://atlas.ohepp-afyadata.org/"'), 1)
        self.assertNotIn('dash-toolbar', html)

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

    def test_dashboard_uses_compact_cards_lists_and_charts(self):
        html = render_to_string("dashboard/index.html", {
            "monthly_submission_chart": "{}", "project_access_chart": "{}",
            "submission_project_chart": "{}",
        })
        self.assertIn('css/dashboard.css', html)
        self.assertEqual(html.count('class="dash-stat"'), 4)
        self.assertEqual(html.count('class="dash-chart"'), 3)
        self.assertEqual(html.count('height: 220,'), 3)
        self.assertIn('height: 200', html)
        self.assertNotIn('rounded-2xl', html)
        self.assertNotIn('text-3xl', html)
        self.assertNotIn('height: 320', html)
