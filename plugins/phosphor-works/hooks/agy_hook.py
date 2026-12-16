#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Antigravity lifecycle hook adapter for the phosphor-works plugin.

Translates Antigravity's camelCase hook payloads into the Claude Code hooks of
this plugin so both harnesses share one guard, one lesson index and one
code-audit loop check:

  python3 -I agy_hook.py pre-tool        PreToolUse -> guard/guard.py
  python3 -I agy_hook.py pre-invocation  PreInvocation -> lessons/lessons.sh hook
  python3 -I agy_hook.py stop            Stop -> audit-stop.sh

pre-tool fails closed: malformed input or an internal error returns deny.
pre-invocation and stop fail open so a hook error never blocks a turn.

Tests: python3 -I test_agy_hook.py
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD_DIR = str(HERE / 'guard')
if GUARD_DIR not in sys.path:
    sys.path.insert(0, GUARD_DIR)  # python3 -I omits script directories from sys.path

MSG_FAILED = ('The guard could not check this call ({}), so it blocks it. Write the command in a simpler form, or '
              'ask the user.')
try:
    import guard  # noqa: E402
except Exception as error:
    guard, IMPORT_ERROR = None, error
else:
    IMPORT_ERROR = None

# Antigravity Stop hook fires again after each continuation; stop forcing after
# this many continuations in one user turn so a broken state cannot spin.
MAX_STOP_CONTINUATIONS = 3
# Evict lesson dedup markers older than this (seconds) when writing a new one.
STATE_TTL_SECONDS = 24 * 3600


def emit(payload):
    print(json.dumps(payload))


def project_dir(data):
    """The agent's working directory from hook input, else its first workspace, else cwd."""
    cwd = data.get('cwd')
    if isinstance(cwd, str) and cwd:
        return cwd
    workspaces = data.get('workspacePaths')
    if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str) and workspaces[0]:
        return workspaces[0]
    return os.getcwd()


def resolve_path(path, base):
    if not path or os.path.isabs(path):
        return path
    return os.path.join(base, path)


def translate_tool_call(data, project):
    """Map an Antigravity PreToolUse payload to a Claude Code guard call, or None to pass through."""
    if not isinstance(data, dict):
        raise ValueError('the hook input is not an object')
    call = data.get('toolCall')
    if not isinstance(call, dict):
        raise ValueError('toolCall is missing or not an object')
    name = call.get('name', '')
    args = call.get('args', {})
    if not isinstance(name, str) or not isinstance(args, dict):
        raise ValueError('toolCall has a field of the wrong type')

    if name == 'run_command':
        command = args.get('CommandLine', '')
        if not isinstance(command, str):
            raise ValueError('CommandLine is not a string')
        return {'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': project}

    if name in ('edit_file', 'write_file'):
        path = args.get('Path', '')
        if not isinstance(path, str):
            raise ValueError('Path is not a string')
        claude_tool = 'Edit' if name == 'edit_file' else 'Write'
        return {'tool_name': claude_tool, 'tool_input': {'file_path': resolve_path(path, project)}, 'cwd': project}

    if name == 'call_mcp_tool':
        server = args.get('ServerName', '')
        tool = args.get('ToolName', '')
        if not isinstance(server, str) or not isinstance(tool, str):
            raise ValueError('ServerName or ToolName is not a string')
        if server == 'afterglow' and tool == 'run':
            inner = args.get('Arguments', {})
            if not isinstance(inner, dict):
                raise ValueError('Arguments is not an object')
            command = inner.get('command', '')
            if not isinstance(command, str):
                raise ValueError('command is not a string')
            return {'tool_name': 'mcp__afterglow__run', 'tool_input': {'command': command}, 'cwd': project}
        return None

    if name == 'mcp_afterglow_run':
        command = args.get('command', '')
        if not isinstance(command, str):
            raise ValueError('command is not a string')
        return {'tool_name': 'mcp__afterglow__run', 'tool_input': {'command': command}, 'cwd': project}

    return None


def cmd_pre_tool(stdin=None):
    """PreToolUse: run the phosphor-works guard and return allow or deny (fail-closed)."""
    try:
        if guard is None:
            raise IMPORT_ERROR
        data = json.load(stdin or sys.stdin)
        project = project_dir(data)
        translated = translate_tool_call(data, project)
        if translated is None:
            emit({'decision': 'allow'})
            return 0
        message = guard.guard_for(project).call(translated)
    except Exception as error:
        reason = MSG_FAILED.format(f'{type(error).__name__}: {error}'[:200])
        emit({'decision': 'deny', 'reason': reason})
        return 0
    if message:
        emit({'decision': 'deny', 'reason': message})
    else:
        emit({'decision': 'allow'})
    return 0


def state_directory():
    override = os.environ.get('PHOSPHOR_LESSONS_STATE')
    if override:
        return Path(override)
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if runtime:
        return Path(runtime) / 'phosphor-works' / 'agy-lessons'
    return Path(tempfile.gettempdir()) / f'phosphor-works-agy-lessons-{os.getuid()}'


def conversation_marker(data):
    cid = data.get('conversationId')
    if isinstance(cid, str) and cid:
        safe = re.sub(r'[^A-Za-z0-9_-]', '_', cid)[:128]
        return state_directory() / f'{safe}.txt'
    transcript = data.get('transcriptPath')
    if isinstance(transcript, str) and transcript:
        digest = hashlib.sha256(transcript.encode('utf-8')).hexdigest()[:32]
        return state_directory() / f't-{digest}.txt'
    return None


def prune_stale_markers(directory, now):
    try:
        for entry in directory.iterdir():
            if entry.is_file() and now - entry.stat().st_mtime > STATE_TTL_SECONDS:
                entry.unlink(missing_ok=True)
    except OSError:
        pass


def cmd_pre_invocation(stdin=None):
    """PreInvocation: inject matching lessons once per user prompt (fail-open)."""
    try:
        data = json.load(stdin or sys.stdin)
        if not isinstance(data, dict):
            emit({})
            return 0
        prompt = (data.get('lastUserInput') or '').strip()
        if len(prompt) < 24:
            emit({})
            return 0

        digest = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
        marker = conversation_marker(data)
        if marker is not None:
            try:
                if marker.read_text(encoding='utf-8').strip() == digest:
                    emit({})
                    return 0
            except OSError:
                pass

        project = project_dir(data)
        env = dict(os.environ)
        env['CLAUDE_PROJECT_DIR'] = project
        result = subprocess.run(
            ['sh', str(HERE / 'lessons' / 'lessons.sh'), 'hook'],
            input=json.dumps({'prompt': prompt, 'cwd': project}),
            capture_output=True,
            text=True,
            timeout=12,
            env=env,
        )

        if marker is not None and result.returncode == 0:
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(digest + '\n', encoding='utf-8')
                prune_stale_markers(marker.parent, time.time())
            except OSError:
                pass

        stdout = (result.stdout or '').strip()
        if not stdout:
            emit({})
            return 0
        payload = json.loads(stdout)
        text = ((payload.get('hookSpecificOutput') or {}).get('additionalContext') or '').strip()
        if text:
            emit({'injectSteps': [{'systemMessage': {'systemMessage': text}}]})
        else:
            emit({})
    except Exception as error:
        print(f'agy_hook pre-invocation: {type(error).__name__}: {error}', file=sys.stderr)
        emit({})
    return 0


def cmd_stop(stdin=None):
    """Stop: run audit-stop.sh and translate block into continue (fail-open)."""
    try:
        data = json.load(stdin or sys.stdin)
        if not isinstance(data, dict):
            emit({'decision': 'stop'})
            return 0

        reason = data.get('terminationReason')
        if reason not in (None, '', 'NO_TOOL_CALL'):
            emit({'decision': 'stop'})
            return 0
        if data.get('fullyIdle') is False:
            emit({'decision': 'stop'})
            return 0
        execution_num = data.get('executionNum', 0)
        if data.get('continuationActive') and isinstance(execution_num, int) and execution_num >= MAX_STOP_CONTINUATIONS:
            emit({'decision': 'stop'})
            return 0

        project = project_dir(data)
        claude_input = {}
        transcript = data.get('transcriptPath')
        if isinstance(transcript, str) and transcript:
            claude_input['transcript_path'] = transcript

        env = dict(os.environ)
        env['CLAUDE_PROJECT_DIR'] = project
        cwd = project if os.path.isdir(project) else None
        result = subprocess.run(
            ['sh', str(HERE / 'audit-stop.sh')],
            input=json.dumps(claude_input),
            capture_output=True,
            text=True,
            timeout=8,
            cwd=cwd,
            env=env,
        )
        stdout = (result.stdout or '').strip()
        if not stdout:
            emit({'decision': 'stop'})
            return 0
        payload = json.loads(stdout)
        if payload.get('decision') == 'block':
            out = {'decision': 'continue'}
            if payload.get('reason'):
                out['reason'] = payload['reason']
            emit(out)
        else:
            emit({'decision': 'stop'})
    except Exception as error:
        print(f'agy_hook stop: {type(error).__name__}: {error}', file=sys.stderr)
        emit({'decision': 'stop'})
    return 0


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ('pre-tool', 'pre-invocation', 'stop'):
        print('Usage: agy_hook.py pre-tool|pre-invocation|stop', file=sys.stderr)
        return 2
    dispatch = {
        'pre-tool': cmd_pre_tool,
        'pre-invocation': cmd_pre_invocation,
        'stop': cmd_stop,
    }
    return dispatch[sys.argv[1]]()


if __name__ == '__main__':
    sys.exit(main())
