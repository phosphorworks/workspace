#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for tools/agy-setup: rules splitting, skill disambiguation, agent translation and excludes.

  python3 -I tools/test_agy_setup.py
"""

import importlib.machinery
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader('agy_setup', str(HERE / 'agy-setup'))
spec = importlib.util.spec_from_loader('agy_setup', loader)
agy_setup = importlib.util.module_from_spec(spec)
loader.exec_module(agy_setup)


def init_git(path):
    subprocess.run(['git', 'init', '-q', str(path)], check=True)
    subprocess.run(['git', '-C', str(path), 'config', 'user.email', 'a@b.c'], check=True)
    subprocess.run(['git', '-C', str(path), 'config', 'user.name', 'A'], check=True)


def make_fake_workspace(root):
    ws = root / 'workspace'
    init_git(ws)
    (ws / 'claude').mkdir()
    (ws / 'claude' / 'conventions.md').write_text('# conventions\n', encoding='utf-8')
    (ws / 'CLAUDE.md').write_text('# workspace\n', encoding='utf-8')
    (ws / '.claude').mkdir()
    (ws / '.claude' / 'settings.json').write_text(
        json.dumps({'enabledPlugins': {'phosphor-works@phosphor-works': True}}),
        encoding='utf-8',
    )
    (ws / '.agents').mkdir()
    (ws / '.agents' / 'hooks.json').write_text('{}\n', encoding='utf-8')

    # phosphor-works plugin
    pw = ws / 'plugins' / 'phosphor-works'
    for skill in ('build', 'pr-wait'):
        d = pw / 'skills' / skill
        d.mkdir(parents=True)
        (d / 'SKILL.md').write_text(f'---\nname: {skill}\ndescription: shared {skill}\n---\nbody\n', encoding='utf-8')
    (pw / 'agents').mkdir(parents=True)
    (pw / 'agents' / 'source-scout.md').write_text(
        '---\nname: source-scout\ndescription: "Read-only scout"\nmodel: sonnet\ntools: Bash, Read, Grep, Glob\n---\n\n'
        'Scout body.\n',
        encoding='utf-8',
    )
    (pw / 'agents' / 'cpp-qt-reviewer.md').write_text(
        '---\nname: cpp-qt-reviewer\ndescription: "C++ reviewer"\n---\n\nCall SendMessage with findings.\n',
        encoding='utf-8',
    )
    (pw / 'hooks').mkdir(parents=True)
    (pw / 'hooks' / 'agy_hook.py').write_text('#!/usr/bin/env python3\n', encoding='utf-8')
    (pw / 'lessons').mkdir(parents=True)
    (pw / 'lessons' / 'shared-qml-trap.md').write_text(
        '---\nid: shared-qml-trap\ntitle: Shared QML trap\nrepos: [all]\ndomains: [qml]\nadded: 2026-12-06\n---\n'
        '<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->\n'
        '<!-- SPDX-License-Identifier: GPL-3.0-or-later -->\n\n'
        'Register every QML file.\n',
        encoding='utf-8',
    )
    (pw / 'lessons' / 'afterglow-shader-trap.md').write_text(
        '---\nid: afterglow-shader-trap\ntitle: Afterglow shader trap\nrepos: [Afterglow]\ndomains: [shader]\nadded: 2026-12-06\n---\n\n'
        'Check buffer budget.\n',
        encoding='utf-8',
    )
    (pw / 'lessons' / 'other-repo-only.md').write_text(
        '---\nid: other-repo-only\ntitle: Website only trap\nrepos: [website]\ndomains: [build]\nadded: 2026-12-06\n---\n\n'
        'Website only.\n',
        encoding='utf-8',
    )

    # afterglow plugin (collides on 'build')
    ag = ws / 'plugins' / 'afterglow'
    for skill in ('build', 'verify-live'):
        d = ag / 'skills' / skill
        d.mkdir(parents=True)
        (d / 'SKILL.md').write_text(f'---\nname: {skill}\ndescription: ag {skill}\n---\nbody\n', encoding='utf-8')
    (ag / 'agents').mkdir(parents=True)
    (ag / 'agents' / 'render-reviewer.md').write_text(
        '---\nname: render-reviewer\ndescription: Afterglow renderer reviewer\n---\n\nRender body.\n',
        encoding='utf-8',
    )
    subprocess.run(['git', '-C', str(ws), 'add', 'claude', 'CLAUDE.md', '.claude', '.agents', 'plugins'], check=True)
    subprocess.run(['git', '-C', str(ws), 'commit', '-q', '-m', 'init'], check=True)
    return ws


class AgySetupTests(unittest.TestCase):
    def test_workspace_preserves_tracked_agents_and_generates_only_subagents(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_fake_workspace(Path(tmp))
            plugins = agy_setup.configure_checkout(ws, ws)
            self.assertEqual(plugins, ['phosphor-works'])
            self.assertEqual((ws / '.agents' / 'hooks.json').read_text(encoding='utf-8'), '{}\n')
            scout = (ws / '.agents' / 'agents' / 'source-scout.md').read_text(encoding='utf-8')
            self.assertIn('model: inherit', scout)
            self.assertIn('- read_file', scout)
            self.assertNotIn('sonnet', scout)
            self.assertNotIn('Grep', scout)
            reviewer = (ws / '.agents' / 'agents' / 'cpp-qt-reviewer.md').read_text(encoding='utf-8')
            self.assertIn('send_message', reviewer)
            status = subprocess.run(['git', '-C', str(ws), 'status', '--porcelain'], capture_output=True, text=True)
            self.assertEqual(status.stdout, '')

    def test_sibling_repo_disambiguates_skills_and_splits_large_claude_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_fake_workspace(root)
            app = root / 'Afterglow'
            init_git(app)
            (app / '.claude').mkdir()
            (app / '.claude' / 'settings.json').write_text(
                json.dumps({'enabledPlugins': {'phosphor-works@phosphor-works': True, 'afterglow@phosphor-works': True}}),
                encoding='utf-8',
            )
            big = '# Afterglow\n\n' + '\n\n'.join(f'## Section {i}\n\n' + ('x' * 5000) for i in range(6))
            (app / 'CLAUDE.md').write_text(big, encoding='utf-8')

            plugins = agy_setup.configure_checkout(app, ws)
            self.assertEqual(plugins, ['phosphor-works', 'afterglow'])

            # Rules split cleanly under 24,000 bytes
            rules = sorted((app / '.agents' / 'rules').glob('repo-*.md'))
            self.assertGreaterEqual(len(rules), 2)
            for rule in rules:
                self.assertLess(len(rule.read_bytes()), 24_000)
                self.assertIn('trigger: always_on', rule.read_text(encoding='utf-8'))

            # Conventions relative path resolves to workspace/claude/conventions.md
            conv = (app / '.agents' / 'rules' / 'conventions.md').read_text(encoding='utf-8')
            self.assertIn('../../../workspace/claude/conventions.md', conv)

            # Colliding 'build' skill excluded from skills.json and wrapped under .agents/skills/
            skills_cfg = json.loads((app / '.agents' / 'skills.json').read_text(encoding='utf-8'))
            for entry in skills_cfg['entries']:
                self.assertEqual(entry['exclude'], ['build'])
            pw_build = (app / '.agents' / 'skills' / 'phosphor-works-build' / 'SKILL.md').read_text(encoding='utf-8')
            ag_build = (app / '.agents' / 'skills' / 'afterglow-build' / 'SKILL.md').read_text(encoding='utf-8')
            self.assertIn('name: phosphor-works-build', pw_build)
            self.assertIn('name: afterglow-build', ag_build)

            # Agents from both plugins present
            self.assertTrue((app / '.agents' / 'agents' / 'source-scout.md').is_file())
            self.assertTrue((app / '.agents' / 'agents' / 'render-reviewer.md').is_file())

            # Hooks point to workspace adapter and omit PreInvocation (lessons are domain-scoped rules)
            hooks_cfg = json.loads((app / '.agents' / 'hooks.json').read_text(encoding='utf-8'))
            cmd = hooks_cfg['phosphor-works']['PreToolUse'][0]['hooks'][0]['command']
            self.assertIn(str(ws / 'plugins' / 'phosphor-works' / 'hooks' / 'agy_hook.py'), cmd)
            self.assertIn('Stop', hooks_cfg['phosphor-works'])
            self.assertNotIn('PreInvocation', hooks_cfg['phosphor-works'])

            # Excluded from git status
            status = subprocess.run(['git', '-C', str(app), 'status', '--porcelain'], capture_output=True, text=True)
            self.assertNotIn('.agents', status.stdout)

    def test_worktree_uses_deep_relative_path_and_clean_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_fake_workspace(root)
            app = root / 'SmallRepo'
            init_git(app)
            (app / 'CLAUDE.md').write_text('# SmallRepo\n\n## Overview\nSmall.\n', encoding='utf-8')
            subprocess.run(['git', '-C', str(app), 'add', 'CLAUDE.md'], check=True)
            subprocess.run(['git', '-C', str(app), 'commit', '-q', '-m', 'init'], check=True)

            wt = root / '.worktrees' / 'feat-test' / 'SmallRepo'
            wt.parent.mkdir(parents=True)
            subprocess.run(['git', '-C', str(app), 'worktree', 'add', '-q', '-b', 'feat/test', str(wt)], check=True)

            plugins = agy_setup.configure_checkout(wt, ws)
            self.assertEqual(plugins, ['phosphor-works'])
            conv = (wt / '.agents' / 'rules' / 'conventions.md').read_text(encoding='utf-8')
            self.assertIn('../../../../../workspace/claude/conventions.md', conv)
            repo_rule = (wt / '.agents' / 'rules' / 'repo.md').read_text(encoding='utf-8')
            self.assertIn('@[CLAUDE.md](../../CLAUDE.md)', repo_rule)

            # Worktree stays clean and removable without --force
            status = subprocess.run(['git', '-C', str(wt), 'status', '--porcelain'], capture_output=True, text=True)
            self.assertEqual(status.stdout, '')
            rm = subprocess.run(['git', '-C', str(app), 'worktree', 'remove', str(wt)], capture_output=True, text=True)
            self.assertEqual(rm.returncode, 0, rm.stderr)

    def test_claude_rules_and_repo_filtered_lessons_compile_to_scoped_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_fake_workspace(root)
            app = root / 'Afterglow'
            init_git(app)
            (app / '.claude' / 'rules').mkdir(parents=True)
            (app / '.claude' / 'rules' / 'mux.md').write_text(
                '---\npaths:\n  - "mux/**"\n  - "afterglow/src/mux/**"\n---\n\n# Mux rules\n\nKeep XDG private.\n',
                encoding='utf-8',
            )
            (app / '.claude' / 'rules' / 'always.md').write_text(
                '# Always rule\n\nApplies everywhere.\n',
                encoding='utf-8',
            )
            (app / 'CLAUDE.md').write_text('# Afterglow\n\nShort.\n', encoding='utf-8')
            subprocess.run(['git', '-C', str(app), 'add', 'CLAUDE.md', '.claude'], check=True)
            subprocess.run(['git', '-C', str(app), 'commit', '-q', '-m', 'init'], check=True)

            agy_setup.configure_checkout(app, ws)

            mux_rule = (app / '.agents' / 'rules' / 'claude-mux.md').read_text(encoding='utf-8')
            self.assertIn('trigger: glob', mux_rule)
            self.assertIn('globs: "mux/**, afterglow/src/mux/**"', mux_rule)
            self.assertIn('description: "Mux rules"', mux_rule)
            self.assertIn('@[mux.md](../../.claude/rules/mux.md)', mux_rule)

            always_rule = (app / '.agents' / 'rules' / 'claude-always.md').read_text(encoding='utf-8')
            self.assertIn('trigger: always_on', always_rule)
            self.assertIn('@[always.md](../../.claude/rules/always.md)', always_rule)

            qml_lessons = (app / '.agents' / 'rules' / 'lessons-qml.md').read_text(encoding='utf-8')
            self.assertIn('trigger: glob', qml_lessons)
            self.assertIn('globs: "**/*.qml, **/*.js"', qml_lessons)
            self.assertNotIn('CMakeLists.txt', qml_lessons)
            self.assertIn('Shared QML trap', qml_lessons)
            self.assertIn(
                '@[shared-qml-trap](../../../workspace/plugins/phosphor-works/lessons/shared-qml-trap.md)',
                qml_lessons,
            )

            shader_lessons = (app / '.agents' / 'rules' / 'lessons-shader.md').read_text(encoding='utf-8')
            self.assertIn('Afterglow shader trap', shader_lessons)
            self.assertIn(
                '@[afterglow-shader-trap](../../../workspace/plugins/phosphor-works/lessons/afterglow-shader-trap.md)',
                shader_lessons,
            )

            # Website-only lesson must not appear in Afterglow
            all_rules = '\n'.join(p.read_text(encoding='utf-8') for p in (app / '.agents' / 'rules').glob('*.md'))
            self.assertNotIn('Website only trap', all_rules)

            # Workspace itself also gets applicable lessons while staying clean in git status
            agy_setup.configure_checkout(ws, ws)
            self.assertTrue((ws / '.agents' / 'rules' / 'lessons-qml.md').is_file())
            self.assertFalse((ws / '.agents' / 'rules' / 'lessons-shader.md').exists())
            ws_status = subprocess.run(['git', '-C', str(ws), 'status', '--porcelain'], capture_output=True, text=True)
            self.assertEqual(ws_status.stdout, '')

    def test_agent_tool_translation_preserves_write_tools_and_keeps_reviewers_readonly(self):
        def rendered_tools(agent_text):
            front = agent_text.split('---\n', 2)[1]
            fields = agy_setup.parse_frontmatter_fields(front)
            return agy_setup.parse_yaml_string_list(fields['tools'])

        with tempfile.TemporaryDirectory() as tmp:
            ws = make_fake_workspace(Path(tmp))
            pw_agents = ws / 'plugins' / 'phosphor-works' / 'agents'
            (pw_agents / 'coder.md').write_text(
                '---\n'
                'name: coder\n'
                'description: "Coding subagent"\n'
                'tools: Read, Edit, Write, Bash, Grep, Glob, WebSearch, WebFetch, Skill, Agent\n'
                '---\n\n'
                'Coder body.\n',
                encoding='utf-8',
            )
            (pw_agents / 'yaml-list.md').write_text(
                '---\n'
                'name: yaml-list\n'
                'description: "YAML list tools"\n'
                'tools:\n'
                '  - read_file # inspect files\n'
                '  - edit_file # edit files\n'
                '---\n\n'
                'Body.\n',
                encoding='utf-8',
            )
            (pw_agents / 'inline-write.md').write_text(
                '---\n'
                'name: inline-write\n'
                'description: "Inline write list"\n'
                'tools: [Read, Write, SendMessage, send_message] # trailing comment\n'
                '---\n\n'
                'Body.\n',
                encoding='utf-8',
            )

            agy_setup.configure_checkout(ws, ws)

            coder = (ws / '.agents' / 'agents' / 'coder.md').read_text(encoding='utf-8')
            self.assertEqual(
                rendered_tools(coder),
                [
                    'read_file',
                    'edit_file',
                    'write_file',
                    'run_command',
                    'manage_task',
                    'search_web',
                    'invoke_subagent',
                    'manage_subagents',
                    'send_message',
                ],
            )
            self.assertIn('commandExecutionPolicy: auto\n', coder)
            self.assertIn('inheritCustomizations: true\n', coder)

            yaml_list = (ws / '.agents' / 'agents' / 'yaml-list.md').read_text(encoding='utf-8')
            self.assertEqual(rendered_tools(yaml_list), ['read_file', 'edit_file', 'send_message'])
            self.assertIn('commandExecutionPolicy: auto\n', yaml_list)

            inline_write = (ws / '.agents' / 'agents' / 'inline-write.md').read_text(encoding='utf-8')
            self.assertEqual(rendered_tools(inline_write), ['read_file', 'write_file', 'send_message'])
            self.assertIn('commandExecutionPolicy: auto\n', inline_write)

            reviewer = (ws / '.agents' / 'agents' / 'cpp-qt-reviewer.md').read_text(encoding='utf-8')
            self.assertEqual(rendered_tools(reviewer), ['read_file', 'run_command', 'send_message'])
            self.assertIn('commandExecutionPolicy: sandbox\n', reviewer)

            scout = (ws / '.agents' / 'agents' / 'source-scout.md').read_text(encoding='utf-8')
            self.assertEqual(rendered_tools(scout), ['run_command', 'manage_task', 'read_file', 'send_message'])
            self.assertIn('commandExecutionPolicy: sandbox\n', scout)

    def test_agent_tool_translation_rejects_unknown_or_empty_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_unknown = Path(tmp) / 'bad-unknown.md'
            bad_unknown.write_text(
                '---\nname: bad\ndescription: "Bad"\ntools: Read, Edti\n---\n\nBody.\n',
                encoding='utf-8',
            )
            with self.assertRaises(ValueError) as ctx:
                agy_setup.translate_agent(bad_unknown, 'phosphor-works')
            self.assertIn('Edti', str(ctx.exception))

            bad_empty = Path(tmp) / 'bad-empty.md'
            bad_empty.write_text(
                '---\nname: empty\ndescription: "Empty"\ntools: [] # none\n---\n\nBody.\n',
                encoding='utf-8',
            )
            with self.assertRaises(ValueError):
                agy_setup.translate_agent(bad_empty, 'phosphor-works')


if __name__ == '__main__':
    unittest.main()
