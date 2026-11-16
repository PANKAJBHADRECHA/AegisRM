from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.ids = []
        self.references = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if "id" in fields:
            self.ids.append(fields["id"])
        for key in ("for", "aria-labelledby"):
            if key in fields:
                self.references.extend(fields[key].split())


class RMUITests(unittest.TestCase):
    def test_workbench_structure_and_accessible_references(self):
        text = (ROOT / "ai_rm/rm.html").read_text()
        document = Document(text)
        self.assertEqual(len(document.ids), len(set(document.ids)))
        self.assertTrue(set(document.references) <= set(document.ids))
        self.assertTrue({"facts", "drafts", "publications", "inspector", "stop", "withdraw", "retry", "role",
                         "allowedActions", "offlineOps", "providerControls", "refreshOps", "operatorToken"} <= set(document.ids))
        self.assertIn('<option value="operator">Operator (offline controls)</option>', text)
        self.assertIn("allowed-events projection", text)
        self.assertIn("fake microcredits", text)
        self.assertIn('role="alert"', text)
        self.assertIn('aria-live="polite"', text)
        self.assertIn('href="/"', text)

    def test_no_provider_or_unsafe_html_or_credential_persistence(self):
        script = (ROOT / "ai_rm/rm.js").read_text()
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("/transcribe", script)
        self.assertNotIn("/speech", script)
        self.assertNotIn("localStorage", script)
        self.assertNotIn("sessionStorage.setItem(key, token)", script)
        self.assertIn('stored("rm-session-" + activeConnection.role, result.session_id)', script)
        self.assertIn("requestGeneration !== generation", script)
        self.assertIn("session.allowed_events", script)
        self.assertIn("/provider-controls", script)
        self.assertIn('can("turn")', script)
        self.assertIn('can("stop")', script)
        self.assertIn('can("consent")', script)
        self.assertIn("PLACEHOLDER_KEY", script)
        self.assertIn("/recordings/", script)
        self.assertIn("/playbacks/authorize", script)
        self.assertIn("/transcripts/", script)

    @unittest.skipUnless(shutil.which("node"), "Node required for executable browser-client unit tests")
    def test_javascript_syntax_and_transport_contracts(self):
        for script in ("rm-client.js", "rm.js"):
            subprocess.run(["node", "--check", str(ROOT / "ai_rm" / script)], check=True, capture_output=True, text=True)
        result = subprocess.run(["node", "--test", "tests/rm_client.test.js"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
