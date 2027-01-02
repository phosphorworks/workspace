#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of how tools/new-repo registers a repository in the workspace."""

import importlib.machinery
import importlib.util
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent


def load():
    loader = importlib.machinery.SourceFileLoader('new_repo', str(HERE / 'tools' / 'new-repo'))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('new_repo', loader))
    loader.exec_module(module)
    return module


def manifest(root):
    """The repositories of workspace.repos."""
    return re.findall(r'^  ([\w-]+):$', (root / 'workspace.repos').read_text(), re.M)


def choices(form):
    """The choices of the Repositories question of an issue form, in their order."""
    question = form.read_text().split('    id: repositories\n', 1)[1].split('  - type:', 1)[0]
    return re.findall(r'^        - ([\w-]+)$', question, re.M)


class Register(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ('workspace.repos', 'CMakeLists.txt', 'CMakePresets.json'):
            shutil.copy(HERE / name, self.root / name)
        shutil.copytree(HERE / 'sync', self.root / 'sync')
        shutil.copytree(HERE / '.github' / 'ISSUE_TEMPLATE', self.root / '.github' / 'ISSUE_TEMPLATE')
        self.tool = load()
        self.tool.HERE = self.root

    def check(self, name, kind, before):
        forms = self.tool.issue_forms()
        self.assertEqual(len(forms), 4)
        old = {form: choices(form) for form in forms}
        self.tool.register(name, kind)
        self.assertIn(name, manifest(self.root))
        json.loads((self.root / 'sync' / 'repos.json').read_text())
        for form in forms:
            new = choices(form)
            self.assertEqual(new[new.index(name) + 1], before, form.name)
            self.assertEqual([choice for choice in new if choice != name], old[form], form.name)

    def test_an_app_is_a_choice_of_each_issue_form(self):
        self.check('Sample', 'app', 'phosphor-libs')

    def test_a_library_is_a_choice_of_each_issue_form(self):
        self.check('phosphor-sample-libs', 'library', 'phosphor-shader-packs')


class Forms(unittest.TestCase):
    def test_each_issue_form_has_every_repository(self):
        for form in load().issue_forms():
            self.assertEqual(sorted(choices(form)), sorted([*manifest(HERE), 'workspace']), form.name)


if __name__ == '__main__':
    unittest.main()
