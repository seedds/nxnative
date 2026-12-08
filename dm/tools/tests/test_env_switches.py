"""docs/env_switches.tsv lists every DM_* switch the code reads, each with a class and a meaning (dm/tools/env_switches.py writes it; class and meaning are kept by hand).
A switch the code reads that the table does not list, a row for a switch nothing reads any more, or a row without a meaning fails here.
So does a manual page that quotes a switch nothing reads as if it still worked: --check names the line, and a small repository here checks that it does."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
TOOL = REPO / 'dm/tools/env_switches.py'


def fill_meanings(table):    # a table written by the tool, with every row given the same meaning: the test is about the mentions, not the meanings
    rows = []
    for line in table.read_text().split('\n'):
        if not line: continue
        f = line.split('\t')
        if f[0] == 'name': rows.append(line); continue
        f = (f + ['', '', ''])[:3]
        rows.append('\t'.join(f[:2] + [f[2] or 'a row']))
    table.write_text('\n'.join(rows) + '\n')


class EnvSwitches(unittest.TestCase):
    def test_table_is_current_and_complete(self):
        r = subprocess.run([sys.executable, str(TOOL), '--check'], cwd=REPO, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def run_tool(self, repo, check=True):
        args = [sys.executable, str(repo / 'dm/tools/env_switches.py')] + (['--check'] if check else [])
        return subprocess.run(args, cwd=repo, capture_output=True, text=True)

    def test_a_manual_mention_of_a_removed_switch_names_its_line(self):
        """A switch nothing reads, quoted in a manual page as a knob, fails --check and names its line; saying it was removed passes.
        A game note keeps what a run used: its mention is a record, so it is counted and not checked."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(['git', 'init', '-q'], cwd=repo, check=True, capture_output=True)
            for d in ('dm/tools', 'dm/host', 'dm/games/0100000000000001', 'docs/reference'):
                (repo / d).mkdir(parents=True)
            shutil.copy(TOOL, repo / 'dm/tools/env_switches.py')
            fake = 'DM_' + 'FAKE'   # built, not written out: this file is a source the scan reads, and a literal getenv("DM_…") in it would be a switch
            (repo / 'dm/host/a.c').write_text(f'int f(void) {{ return getenv("{fake}") != 0; }}\n')
            (repo / 'dm/games/settings.tsv').write_text('')
            doc, note = repo / 'docs/reference/fake.md', repo / 'dm/games/0100000000000001/README.md'

            def check():
                subprocess.run(['git', 'add', '-A'], cwd=repo, capture_output=True)
                return self.run_tool(repo)

            check()
            self.run_tool(repo, check=False)    # the table for the switches the code reads, whatever else the copied tool's source quotes
            fill_meanings(repo / 'docs/env_switches.tsv')

            doc.write_text('Set `DM_GONE=1` to see the old behaviour.\n')
            r = check()
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn('docs/reference/fake.md:1: DM_GONE', r.stdout, r.stdout + r.stderr)

            doc.write_text('`DM_GONE=1` (since removed) turned it off.\n')
            r = check()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            doc.write_text('Nothing about a switch here.\n')
            note.write_text('Tried `DM_GONE=1`, it did not help.\n')
            r = check()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('game notes', r.stdout)


if __name__ == '__main__':
    unittest.main()
