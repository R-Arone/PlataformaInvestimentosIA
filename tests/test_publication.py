"""A source-only distribution starts empty and handles omitted local artifacts."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from aporte_brasil.core import installer_builder
from aporte_brasil.ai import model_comparison
import test_app as baseline


class PublicationTests(unittest.TestCase):
    setUp = baseline.AppTests.setUp
    tearDown = baseline.AppTests.tearDown

    def test_fresh_database_has_no_selected_assets_or_trades(self):
        self.assertEqual(baseline.app.state()['assets'], [])
        with baseline.app.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM trades').fetchone()[0], 0)
            self.assertEqual(baseline.app.settings(c)['sectors'], [])


class OptionalArtifactTests(unittest.TestCase):
    def test_historical_panel_is_unavailable_without_the_local_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(model_comparison.public_state(Path(folder), {})['status'], 'unavailable')

    def test_installer_is_unavailable_without_reviewed_packaging_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'app.py').write_text('# synthetic source\n')
            builder = installer_builder.Builder(root)
            self.assertFalse(builder.availability()[0])
            with self.assertRaises(ValueError):
                builder.start()

    def test_installer_contains_the_portfolio_and_document_research_components(self):
        root = Path(__file__).resolve().parents[1]
        index = (root / 'static/index.html').read_text(encoding='utf-8')
        resources = set(re.findall(r'(?:src|href)="/([^"/]+\.(?:js|css|svg))"', index))
        self.assertIn('portfolio-evolution.js', resources)
        self.assertLessEqual(resources, set(installer_builder.STATIC))
        self.assertLessEqual({'aporte_brasil/portfolio/evolution.py', 'aporte_brasil/market/portfolio_history.py',
                              'aporte_brasil/company/issuer_documents.py'}, installer_builder.MODULES)


if __name__ == '__main__':
    unittest.main()
