# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""The rules that every phosphor-works repository shares, and the reading of a command line.

The guard catches the plain form of a mistake that a session makes in good faith: `pkill NAME`, `sudo`,
`git add -A`, `git push origin main`, an install of the build, an edit of a generated file. It is not a security
boundary. A shell is too expressive for a list of command shapes to be complete, and a program that wants to get
past the guard can write a script and run it. So the guard reads a command line simply, and a rule covers the
spelling that a session types, not every spelling that the shell accepts. Do not add rules for unusual spellings
(commands hidden in parallel, find -exec, nested quoting, encoded delimiters): that work never ends and makes the
guard slow and fragile. Add a rule only for a mistake that a session made, or would make, in its plain form.

How a Bash command is read: the bodies of here-documents (commit messages) are text. Comments are left out, and
nothing is special inside single quotes. The rest is split into simple commands at ; & | newlines, parentheses and
backquotes outside quotes, and each one is tokenized with its quotes removed. The commands in $(...) and
backquotes are read too, nested ones included, and so is the script of `bash -c` (also `bash -lc`), `sh -c`,
`zsh -c`, `dash -c` and `eval`. The words in front of a command (VAR=value, env, timeout, nice, nohup, sudo,
systemd-run, run-slot...) are skipped, and the variables that they set are kept for the rules that look at the environment.
A nested shell inherits the variables and wrappers of the command that starts it. One shape of cd moves the git
checks to its directory, `cd DIR && ...`. DIR is written out, or built from variables that the line set earlier.
Every other cd keeps the directories before it too (see Guard.track_places).

The core holds no application names: the messages and the paths that differ come from the CONFIG of the
repository module (repos/<name>.py), which may also have a check() for rules that are too behavioral for config.
"""

import glob
import os
import re
import shlex
import subprocess

# Reading a command line

SEPARATORS = ';&|()\n`'
# Words that run the command after them: skipped, with their options, to find the command itself
WRAPPERS = set(
    'then do else elif if while until ! { } time nohup env exec command builtin xargs timeout nice ionice stdbuf '
    'setsid unbuffer systemd-run dbus-run-session run-slot sudo doas pkexec run0 valgrind heaptrack strace ltrace '
    'catchsegv'
    .split()
)
# Wrapper options that take the next word as their value
WRAPPER_VALUES = {
    'env': {'-C', '--chdir', '-u', '--unset', '-S', '--split-string'},
    'timeout': {'-s', '--signal', '-k', '--kill-after'},
    'nice': {'-n', '--adjustment'},
    'ionice': {'-c', '--class', '-n', '--classdata', '-p', '--pid'},
    'stdbuf': {'-i', '--input', '-o', '--output', '-e', '--error'},
    'xargs': {'-I', '--replace', '-d', '--delimiter', '-a', '--arg-file', '-E', '-n', '--max-args', '-P', '-s'},
    'exec': {'-a'},
    'time': {'-f', '--format', '-o', '--output'},
    'systemd-run': {'-p', '--property', '-E', '--setenv', '-u', '--unit', '--description', '--slice', '-M',
                    '--machine', '--uid', '--gid', '--nice', '--working-directory'},
    'dbus-run-session': {'--config-file', '--dbus-daemon'},
    'strace': {'-o', '-e', '-p', '-s', '-u', '-E', '--output', '--trace', '--string-limit', '--user', '--env'},
    'ltrace': {'-o', '-e', '-p', '-s', '-u', '--output'},
}
# Standalone run-slot flags that manage slots instead of wrapping a command
RUN_SLOT_STANDALONE = {'--status', '--free', '--help', '-h'}
# Query subtools of `ninja -t`: they read the build graph and run no build commands
NINJA_QUERY_TOOLS = {'list', 'commands', 'inputs', 'multi-inputs', 'deps', 'missingdeps',
                     'graph', 'query', 'targets', 'compdb', 'compdb-targets', 'rules'}
NINJA_VALUE_OPTS = {'-C', '-f', '-j', '-k', '-l', '-d', '-w'}
MAKE_VALUE_OPTS = {'-C', '--directory', '-E', '--eval', '-f', '--file', '--makefile',
                   '-I', '--include-dir', '-o', '--old-file', '--assume-old',
                   '-W', '--what-if', '--new-file', '--assume-new'}
MAKE_OPTIONAL_NUM_OPTS = {'-j', '--jobs', '-l', '--load-average', '--max-load'}
MAKE_DRY_LONG = {'--help', '--version', '--dry-run', '--just-print', '--recon', '--question'}
# Debuggers that start the program after these words: gdb --args PROGRAM, lldb -- PROGRAM, rr record PROGRAM
DEBUGGER_STARTS = {'gdb': '--args', 'lldb': '--', 'rr': 'record'}
SHELLS = {'bash', 'sh', 'zsh', 'dash'}
# Words of compound commands: the guard does not follow which of the commands in them run
KEYWORDS = set('if then else elif fi while until do done for select case esac function { } ! coproc'.split())
KILL_BY_NAME = {'pkill', 'killall', 'killall5', 'skill'}
PRIVILEGED = {'sudo', 'sudoedit', 'doas', 'su', 'pkexec', 'run0'}
INSTALL_TARGET = re.compile(r'^install(/(strip|local|fast))?$')
TEMPORARY = ('/tmp/', '/var/tmp/')
# The largest git add --pathspec-from-file list that the guard reads (1 MiB). A larger list is broad.
PATHSPEC_FILE_LIMIT = 1 << 20
# A directory the guard cannot know before the shell runs: $(...), $VAR, a backquote command, cd -, GIT_DIR
UNKNOWN = object()
EDIT_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
GIT_VALUE_OPTIONS = ('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env')
# git subcommands that change a repository: refused in a protected sibling repository
GIT_WRITES = {'add', 'stage', 'commit', 'push', 'rm', 'mv', 'reset', 'checkout', 'switch', 'rebase', 'merge',
              'cherry-pick', 'revert', 'tag', 'restore', 'stash', 'apply', 'am'}
# Refused in the main checkout of a phosphor-works repository, which every session shares and which stays on main.
# push is not here: a branch made in a worktree can be pushed from anywhere. checkout and switch to main pass.
MAIN_CHECKOUT_WRITES = GIT_WRITES - {'push'}


class Command:
    """One simple command: its environment changes (('set', NAME, VALUE), ('unset', NAME) or ('clear',)), the
    wrappers in front of it, the directories that its wrappers run it in, its command word and its arguments."""

    __slots__ = ('env', 'wrappers', 'chdirs', 'word', 'args', 'nested', 'before', 'after')

    def __init__(self, env, wrappers, chdirs, word, args, nested=False, before='', after=''):
        self.env, self.wrappers, self.chdirs, self.word, self.args = env, wrappers, chdirs, word, args
        self.nested = nested  # in parentheses, a $(...) or a pipeline
        # The separators before and after the command, without newlines. '' is the start or end of the line.
        # A newline alone is ';'. Others are '&&', '||', or text such as '|', '&', '(' and ';;'.
        self.before, self.after = before, after

    def like(self, **changes):
        """A copy with CHANGES."""
        fields = {name: getattr(self, name) for name in self.__slots__}
        return Command(**{**fields, **changes})

    def sets(self, name):
        """Whether this command's own words (or the shell that runs it) set NAME."""
        return any(c[0] == 'set' and c[1] == name for c in self.env)


def strip_heredocs(command):
    """The command with the bodies of its here-documents left out: they are text (commit messages, PR bodies)."""
    out, pos = [], 0
    for m in re.finditer(r'<<-?[ \t]*([\'"]?)([A-Za-z_][A-Za-z0-9_]*)\1', command):
        if m.start() < pos:
            continue
        body = command.find('\n', m.end())
        if body < 0:
            break
        end = re.compile(r'^[ \t]*%s[ \t]*$' % re.escape(m.group(2)), re.M).search(command, body + 1)
        if not end:
            break
        out.append(command[pos : body + 1])
        pos = end.end()
    out.append(command[pos:])
    return ''.join(out)


def redirections(command):
    """COMMAND with each redirection operator that holds a separator character written without that character.
    &> and &>> become > and >>, >| becomes >, and >& and <& become > and <. Then `2>&1` and `&>FILE` do not
    read as a command sent to the background. Quoted text stays as it is."""
    out, i, quote = [], 0, ''
    while i < len(command):
        ch = command[i]
        if ch == '\\' and quote != "'":
            out.append(command[i : i + 2])
            i += 2
            continue
        if ch in '\'"' and quote in ('', ch):
            quote = '' if quote else ch
        elif not quote:
            for old, new in (('&>>', ' >>'), ('&>', ' >'), ('>|', '>'), ('>&', '>'), ('<&', '<')):
                if command.startswith(old, i):
                    out.append(new)
                    i += len(old)
                    break
            else:
                old = None
            if old:
                continue
        out.append(ch)
        i += 1
    return ''.join(out)


def tokens(command):
    command = redirections(command)
    lex = shlex.shlex(command, posix=True, punctuation_chars=SEPARATORS)
    lex.whitespace = ' \t\r'
    lex.whitespace_split = True
    lex.commenters = ''
    try:
        return list(lex)
    except ValueError:  # unbalanced quotes: split at whitespace and separators, quotes dropped
        return re.findall(r'[%s]+|[^\s%s]+' % (re.escape(SEPARATORS), re.escape(SEPARATORS)),
                          command.replace('"', '').replace("'", ''))


def without_substitutions(command):
    """(the command line with each $(...) and backquote command as one word, $SUBST; the bodies of those commands).
    Quotes are followed as the shell follows them: nothing is special inside single quotes or after a #."""
    out, bodies, i, quote, word_start = [], [], 0, '', True
    while i < len(command):
        ch = command[i]
        if quote == "'" or (not quote and ch == '#' and word_start):
            end = command.find("'", i) if quote else command.find('\n', i + 1)
            end = len(command) if end < 0 else end + (quote == "'")
            if quote:  # a comment is left out: it is not a command, and its apostrophes are not quotes
                out.append(command[i:end])
            i, quote, word_start = end, '', False
            continue
        if ch == '\\':
            if command[i + 1 : i + 2] != '\n':  # a backslash before a newline joins the lines
                out.append(command[i : i + 2])
            i, word_start = i + 2, False
            continue
        word_start = not quote and ch in ' \t\n;&|('
        if ch in '\'"' and quote in ('', ch) and not (ch == "'" and quote):
            quote = '' if quote else ch
        if command.startswith('$(', i):
            depth, j = 1, i + 2
            while j < len(command) and depth:
                depth += {'(': 1, ')': -1}.get(command[j], 0)
                j += 1
            if not depth:
                out.append('$SUBST')
                bodies.append(command[i + 2 : j - 1])
                i = j
                continue
        elif ch == '`':
            j = command.find('`', i + 1)
            if j >= 0:
                out.append('$SUBST')
                bodies.append(command[i + 1 : j])
                i = j + 1
                continue
        out.append(ch)
        i += 1
    return ''.join(out), bodies


def simple_commands(command):
    """Every simple command (a Command) in a command line, including the ones in a command substitution. A
    substitution inside single quotes or a comment is text, as in the shell."""
    command = strip_heredocs(command)
    lines, pending = [], [(command, False)]
    while pending:
        text, nested = pending.pop()
        line, bodies = without_substitutions(text)
        lines.append((line, nested))
        pending += [(body, True) for body in bodies]
    for line, nested in lines:
        words, depth, start, pending, between = [], 0, 0, None, []
        for tok in tokens(line) + [None]:
            if tok is not None and not all(ch in SEPARATORS for ch in tok):
                if not words:  # a command starts: the separators since the last one end that one
                    raw = ''.join(between)
                    separator = raw.replace('\n', '') or (';' if '\n' in raw and pending else '')
                    if pending:
                        yield finish(pending, separator)
                    pending, between, start = (None, separator), [], depth
                words.append(tok)
                continue
            if words:
                pending, words = (split_wrappers(words), pending[1], nested or start > 0), []
            if tok is None:
                raw = ''.join(between)
                if pending and pending[0]:
                    yield finish(pending, raw.replace('\n', '') or (';' if '\n' in raw else ''))
            else:
                between.append(tok)
                depth = max(0, depth + tok.count('(') - tok.count(')'))


def finish(pending, after):
    """The Command of a simple command, with the separators around it."""
    cmd, before, nested = pending
    piped = any('|' in t and '||' not in t for t in (before, after))  # a pipeline runs in subshells
    cmd.nested, cmd.before, cmd.after = nested or piped, before, after
    return cmd


def split_wrappers(words):
    """The Command of the words of one simple command."""
    env, wrappers, chdirs, i = [], [], [], 0
    while i < len(words):
        w = words[i]
        name = os.path.basename(w)
        if m := re.match(r'^([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)$', w, re.S):
            if m.group(2):  # NAME+=value appends NAME's value and value. ('set', NAME, VALUE, 'append')
                env.append(('set', m.group(1), '${%s}%s' % (m.group(1), m.group(3)), 'append'))
            else:
                env.append(('set', m.group(1), m.group(3)))
            if m.group(1) in ('GIT_DIR', 'GIT_WORK_TREE'):
                chdirs.append('$')  # git then runs elsewhere
            i += 1
        elif name in WRAPPERS:
            if name == 'run-slot' and (i + 1 == len(words) or words[i + 1] in RUN_SLOT_STANDALONE
                                       or words[i + 1].startswith('--free=')):
                return Command(env, wrappers, chdirs, name, words[i + 1 :])
            wrappers.append(name)
            values = WRAPPER_VALUES.get(name, set())
            i += 1
            while i < len(words):
                a = words[i]
                value = words[i + 1] if i + 1 < len(words) else None
                if name == 'env' and a in ('-i', '--ignore-environment', '-'):
                    env.append(('clear',))
                elif name == 'env' and a in ('-u', '--unset') and value is not None:
                    env.append(('unset', value))
                    i += 1
                elif name == 'env' and a.startswith('--unset='):
                    env.append(('unset', a.split('=', 1)[1]))
                elif name == 'env' and re.match(r'^-u.', a):
                    env.append(('unset', a[2:]))
                elif name == 'env' and a in ('-C', '--chdir') and value is not None:
                    chdirs.append(value)
                    i += 1
                elif name == 'env' and a.startswith('--chdir='):
                    chdirs.append(a.split('=', 1)[1])
                elif name == 'env' and re.match(r'^-C.', a):
                    chdirs.append(a[2:])
                elif name == 'systemd-run' and a in ('-E', '--setenv') and value is not None:
                    n, _, v = value.partition('=')
                    env.append(('set', n, v))
                    i += 1
                elif a in values:
                    i += 1
                elif not (a.startswith('-') and a != '-') and not (
                        name == 'timeout' and re.match(r'^[\d.]+[smhd]?$', a)):
                    break
                i += 1
        else:
            return Command(env, wrappers, chdirs, name, words[i + 1 :])
    return Command(env, wrappers, chdirs, '', [])


def environment(changes):
    """The environment of a command: this session's, with CHANGES applied in order. A value that the shell expands
    is None: the guard cannot know it."""
    env = dict(os.environ)
    for change in changes:
        if change[0] == 'clear':
            env.clear()
        elif change[0] == 'unset':
            env.pop(change[1], None)
        else:
            env[change[1]] = None if any(mark in change[2] for mark in '$`*?[~') else change[2]
    return env


def short_flags(arg):
    return arg[1:] if re.match(r'^-[A-Za-z]+$', arg) else ''


def under_tmp(path):
    """An absolute path, written out, under /tmp or /var/tmp. A relative path, ~ or $VAR is resolved by the shell,
    in a place the guard does not know."""
    return isinstance(path, str) and path.startswith('/') and os.path.realpath(path).startswith(TEMPORARY)


def shell_script(cmd):
    """The script that a shell's -c (also a combined flag like -lc) or eval runs, or None."""
    if cmd.word in SHELLS:
        flag = next((k for k, a in enumerate(cmd.args) if a == '-c' or 'c' in short_flags(a)), None)
        if flag is not None and flag + 1 < len(cmd.args):
            return cmd.args[flag + 1]
    elif cmd.word == 'eval' and cmd.args:
        return ' '.join(cmd.args)
    return None


# Directories

def expand(text, variables):
    """TEXT with each $NAME and ${NAME} replaced by its value in VARIABLES (the variables that a plain assignment
    set earlier in the command line), or None when any other expansion is left: the shell decides it."""
    def value(m):
        found = (variables or {}).get(m.group(1) or m.group(2))
        if found is None:
            raise LookupError
        return found
    try:
        text = re.sub(r'\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))', value, text)
    except LookupError:
        return None
    return None if '$' in text or '`' in text else text


def target_path(base, target, variables=None):
    """The absolute path that `cd TARGET` from BASE names, or UNKNOWN when the shell decides. The shell decides an
    expansion that is not a variable of the command line, a glob or {a,b}, cd -, cd -N and cd +N. The directory
    need not exist."""
    target = expand(target, variables) if base is not UNKNOWN and target != '-' else None
    # A glob or a brace expansion (the guard cannot tell a quoted one), and -N or +N of the directory stack, are
    # the shell's to decide
    if target is None or any(ch in target for ch in '*?[{') or re.fullmatch(r'[-+][0-9]+', target):
        return UNKNOWN
    return os.path.abspath(os.path.join(base, os.path.expanduser(target)))


def resolve(base, target, variables=None):
    """Where `cd TARGET` from BASE lands: target_path, or its nearest existing parent. A directory that mkdir made
    earlier in the command belongs to the repository of its nearest existing parent. A glob that matches one
    directory lands there, and any other glob is UNKNOWN."""
    path = target_path(base, target, variables)
    if path is UNKNOWN and base is not UNKNOWN and any(ch in target for ch in '*?['):
        pattern = expand(target, variables)
        found = glob.glob(os.path.join(base, os.path.expanduser(pattern))) if pattern is not None else []
        return os.path.abspath(found[0]) if len(found) == 1 and os.path.isdir(found[0]) else UNKNOWN
    return path if path is UNKNOWN else existing_dir(path)


def main_checkout(repo):
    """The main working tree of the repository at REPO. A linked worktree (git worktree add, .claude/worktrees/...)
    has a .git file that names its git directory, whose commondir file names the main .git directory. Read without
    running git. Anything unexpected keeps REPO."""
    try:
        with open(os.path.join(repo, '.git')) as f:
            line = f.readline().strip()
        if not line.startswith('gitdir:'):
            return repo
        gitdir = os.path.join(repo, line[len('gitdir:') :].strip())
        with open(os.path.join(gitdir, 'commondir')) as f:
            common = os.path.realpath(os.path.join(gitdir, f.readline().strip()))
    except (OSError, UnicodeDecodeError):  # the main checkout's .git is a directory
        return repo
    return os.path.dirname(common) if os.path.basename(common) == '.git' else repo


def existing_dir(path):
    """PATH, or its nearest parent that exists as a directory."""
    path = os.path.realpath(path)
    while path != '/' and not os.path.isdir(path):
        path = os.path.dirname(path)
    return path


def suite_main_checkout(directory):
    """(name, top) when DIRECTORY is in the main checkout of a phosphor-works repository, else None. A repository
    of the suite sits beside workspace/, which holds workspace.repos. A linked worktree (its .git is a file) is not a
    main checkout, and neither is a repository with no commit yet (a new one, before its first commit)."""
    top = toplevel(existing_dir(directory))
    if not top or not os.path.isdir(os.path.join(top, '.git')):
        return None
    if not os.path.isfile(os.path.join(os.path.dirname(top), 'workspace', 'workspace.repos')):
        return None
    try:
        born = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', 'HEAD'], capture_output=True, timeout=5,
                              cwd=top).returncode == 0
    except (OSError, subprocess.SubprocessError):
        born = True
    return (os.path.basename(top), top) if born else None


def toplevel(directory):
    """The top of the git working tree that holds DIRECTORY, or None."""
    try:
        out = subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True, text=True, timeout=5,
                             cwd=directory)
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.stdout.strip() or None) if out.returncode == 0 else None


# git

def git_subcommand(args):
    """The git subcommand and its arguments, after git's own options (-C dir, -c key=value...)."""
    i = 0
    while i < len(args) and args[i].startswith('-'):
        i += 1 + (args[i] in GIT_VALUE_OPTIONS)
    return (args[i], args[i + 1 :]) if i < len(args) else ('', [])


def git_directory(args, cwd, variables=None):
    """The directory git runs in: CWD, then its own -C options (they stack, like cd)."""
    directory, i = cwd, 0
    while i < len(args) and args[i].startswith('-'):
        if args[i] == '-C' and i + 1 < len(args):
            directory = resolve(directory, args[i + 1], variables)
        elif args[i].startswith(('--git-dir', '--work-tree')):
            directory = UNKNOWN
        i += 1 + (args[i] in GIT_VALUE_OPTIONS)
    return directory


def mentions(line, name):
    """How many words of the command LINE name the file NAME (its base name, as a whole word). The words include
    the values of the line's assignments. The text of a here-document and the message of git commit, tag, merge,
    stash or notes (-m, --message) do not count."""
    pattern = re.compile(r'(?<![\w.-])%s(?![\w.-])' % re.escape(name))
    count = 0
    for cmd in simple_commands(line):
        message = cmd.word == 'git' and git_subcommand(cmd.args)[0] in ('commit', 'tag', 'merge', 'stash', 'notes')
        skip = False
        count += sum(len(pattern.findall(str(c[2]))) for c in cmd.env if c[0] == 'set')
        for a in [cmd.word, *cmd.args]:
            if skip:
                skip = False
            elif message and a in ('-m', '--message'):
                skip = True
            elif not (message and (a.startswith('--message=') or re.match(r'^-[A-Za-z]*m.', a))):
                count += len(pattern.findall(a))
    return count


def current_branch(directory):
    """The branch checked out in DIRECTORY, or None when git cannot tell."""
    try:
        out = subprocess.run(['git', 'symbolic-ref', '--short', '-q', 'HEAD'], capture_output=True, text=True,
                             timeout=5, cwd=directory)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


# Messages. The repository's CONFIG overrides any of them, and names its applications there.

# The type labels of a workspace issue (see "Issues" in claude/conventions.md).
ISSUE_TYPES = ('bug', 'enhancement', 'documentation', 'decision')

MESSAGES = {
    'issue_labels': ('A workspace issue needs a `repo: NAME` label for each repository it changes and a type label '
                     '(bug, enhancement, documentation or decision): gh issue create -R phosphorworks/workspace '
                     '--label "repo: NAME" --label enhancement. Add an area label and the milestone where they fit. '
                     'See "Issues" in claude/conventions.md.'),
    'broad': ('Stage files by name: git add path..., or --pathspec-from-file=FILE with one name on each line. '
              'Do not use -A, -u, ., *, :/ or commit -a. Do not give a pathspec list that the guard cannot read, '
              'such as standard input or a $VAR file name.'),
    'push': ('Do not force-push with --force, -f, a +refspec or --mirror. To update your own pull request branch '
             'after a rebase onto origin/main, use git push --force-with-lease origin BRANCH. Never force-push main.'),
    'push_main': ('Never push to main. Push a branch and open a pull request. Merge your pull request through '
                  'workspace/tools/pr-wait when checks pass. '
                  'If this command makes the branch, name it: git push -u origin BRANCH.'),
    'push_unknown': ('This push names no branch, and the command runs git in a directory the guard cannot '
                     'resolve. Name the branch: git push -u origin BRANCH.'),
    'pkill': ('pkill and killall match by name: the name can match a program that the user runs on this desktop, '
              'and the pattern can match the shell that runs the command. Use `pgrep -a NAME`, then `kill PID` on '
              'a process that you started.'),
    'pgrep_kill': ("kill with the PIDs that pgrep or pidof found can match the user's own programs, and pgrep -f "
                   'also matches the shell that runs the command, because its command line holds the pattern. '
                   'List the processes with `pgrep -a NAME`. Then run `kill PID` with the numbers in a separate '
                   'command.'),
    'sudo': ('Do not use sudo, su, doas, pkexec or run0. The user installs system packages. Tell the user what you '
             'need and why.'),
    'install': ('Never install or uninstall the build (cmake --install, the install or uninstall target, '
                'cmake_install.cmake). The user installs it. Only an install into a temporary directory '
                '(--prefix /tmp/... or DESTDIR=/tmp/... on the command itself) is allowed.'),
    'run_slot': ('Run every build and test through workspace/tools/run-slot. It acquires one of the build slots and '
                 'enforces the 15G memory cap. Prefix the command with workspace/tools/run-slot, or wrap a shell '
                 'command with workspace/tools/run-slot bash -c "...". For a measurement, pass --exclusive.'),
    'main_checkout': ('{top} is the main checkout of {name}. Every session shares it, so it stays on main and no '
                      'session changes it. Work in a worktree of your own: workspace/tools/change start NAME {name} '
                      '(then tools/change path NAME), or git -C {top} worktree add ../.worktrees/NAME/{name} -b NAME '
                      'origin/main.'),
    'pathspec_file': ('git add --pathspec-from-file reads a file that does not exist yet, or that another part of '
                      'this command names. The guard reads the file before the command runs. So write the file in '
                      'an earlier command, and then run git add.'),
    'uncertain_cd': ('git may still run in a directory that this command was in before a cd. A cd moves the '
                     'check only in this shape: cd DIR && git add a.txt && git commit. The cd starts the command '
                     'or follows a ; or a newline. && or a pipe joins the commands after it. Or use git -C DIR.'),
    'sibling': ('{path} is in {name}, which changes only through its own branch and pull request. Tell the user '
                'what it needs and why.'),
    'generated': '{rel} is generated. Change its source, then run: {command}',
    'build_tree': '{rel} is in a build tree. Change the source or CMake code that makes it.',
    'local': ('{paths} are local state and never go into git, and `git add -f` would bypass .gitignore. Stage only '
              'source files, by name.'),
}

# Local state that never goes into git, in every repository: Python caches, build trees (build/, build-asan/),
# .cache and Claude Code's own state. A file whose name starts with "build" is a source file (build-inspector.luau),
# and so is a skill called build (plugins/<plugin>/skills/build/SKILL.md).
LOCAL_PATHS = [
    (r'(^|/)(__pycache__|\.cache)(/|$)|(^|(?<!skills)/)build([^/]*/|[^/.]*$)', '__pycache__/, build*/, .cache/'),
    (r'(^|/)\.claude/(worktrees|audit-|final-report|settings\.local|scheduled_tasks)',
     '.claude/worktrees/, .claude/settings.local.json, the .claude/audit-* ledgers'),
    (r'(^|/)\.agents/(agents(/|$)|rules/(claude|lessons)-[^/]+\.md$)',
     '.agents/agents/, .agents/rules/claude-*.md, .agents/rules/lessons-*.md'),
]
BUILD_TREE = r'^(build[^/]*|\.cache)/'

# The fields of a repository's CONFIG, with their defaults
DEFAULTS = {
    'messages': {},          # key -> text: overrides MESSAGES
    'local_paths': [],       # (regex, label) pairs that add to LOCAL_PATHS
    'build_tree': BUILD_TREE,  # regex over a path relative to the project: a tree that a build writes
    'generated': {},         # path relative to the project -> the command that makes it
    'protected_siblings': (),  # names of the checkouts beside this one that a session must not change
    'command_tools': (),     # tools other than Bash whose tool_input.command is a shell command
}


def configure(config):
    """The full configuration of a repository: DEFAULTS with CONFIG over them."""
    merged = dict(DEFAULTS)
    merged.update(config or {})
    messages = dict(MESSAGES)
    messages.update(merged['messages'])
    local = LOCAL_PATHS + list(merged['local_paths'])
    merged['local_regex'] = re.compile('|'.join('(?:%s)' % r for r, _ in local))
    if 'local' not in merged['messages']:
        messages['local'] = messages['local'].format(paths=', '.join(label for _, label in local))
    merged['messages'] = messages
    merged['build_regex'] = re.compile(merged['build_tree'])
    return merged


class Scope:
    """One shell and what the guard knows of it.

    - places: the directories a later git may run in. It only grows, so it holds every directory of the line.
    - chain: the directory of a `cd DIR && ...` chain while its commands run, else None (Guard.track_places).
    - state: what a repository's check keeps across the commands of the line.
    - env and wrappers: the environment changes and wrappers that its commands inherit.
    - variables: the values of plain assignments (NAME=value, export NAME=value).
    - line: the whole command line."""

    def __init__(self, places, state=None, env=(), wrappers=(), variables=None, line=''):
        self.places, self.state, self.env, self.wrappers = places, dict(state or {}), list(env), list(wrappers)
        self.variables, self.line = dict(variables or {}), line
        self.chain, self.after_exit, self.compound, self.readonly = None, False, False, set()

    @property
    def in_run_slot(self):
        return 'run-slot' in self.wrappers


class Guard:
    """The checks of one repository. REPO is its module: CONFIG, and an optional check(cmd, guard, scope)."""

    def __init__(self, repo, project=None, tool='Bash'):
        self.repo = repo
        self.config = configure(getattr(repo, 'CONFIG', {}))
        self.project = project or os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd()
        self.tool = tool
        self.cwd = None
        self._siblings = None

    def message(self, key, **fields):
        text = self.config['messages'][key]
        return text.format(**fields) if fields else text

    # The tool call

    def call(self, call):
        """The message that blocks the hook input CALL, or None. A malformed input raises ValueError."""
        if not isinstance(call, dict):
            raise ValueError('the hook input is not an object')
        tool = call.get('tool_name', '')
        params = call.get('tool_input', {})
        cwd = call.get('cwd')
        if not isinstance(tool, str) or not isinstance(params, dict) or not (cwd is None or isinstance(cwd, str)):
            raise ValueError('the hook input has a field of the wrong type')
        self.tool = tool
        if tool == 'Bash' or tool in self.config['command_tools']:
            command = params.get('command', '')
            if not isinstance(command, str):
                raise ValueError('the command is not a string')
            return self.bash(command, cwd)
        if tool in EDIT_TOOLS:
            path = params.get('file_path') or params.get('notebook_path') or ''
            if not isinstance(path, str):
                raise ValueError('the path is not a string')
            return self.edit(path)
        return None

    # Edits

    def siblings(self):
        """{name: root/} of the protected checkouts beside the main checkout of this project."""
        if self._siblings is None:
            names = self.config['protected_siblings']
            top = toplevel(self.project) if names else None
            base = main_checkout(os.path.realpath(top or self.project))
            self._siblings = {n: os.path.realpath(os.path.join(base, '..', n)) + '/' for n in names}
        return self._siblings

    def sibling(self, path):
        """The name of the protected sibling repository that holds PATH, or None."""
        real = os.path.realpath(path) + '/'
        return next((name for name, root in self.siblings().items() if real.startswith(root)), None)

    def edit(self, path):
        if name := self.sibling(path):
            return self.message('sibling', path=path, name=name)
        if shared := suite_main_checkout(os.path.dirname(os.path.realpath(path))):
            return self.message('main_checkout', name=shared[0], top=shared[1])
        real = os.path.realpath(path)
        project = os.path.realpath(self.project) + '/'
        if not real.startswith(project):
            return None
        rel = real[len(project) :]
        if rel in self.config['generated']:
            return self.message('generated', rel=rel, command=self.config['generated'][rel])
        if self.config['build_regex'].match(rel):
            return self.message('build_tree', rel=rel)
        return None

    # Bash

    def bash(self, command, cwd=None, scope=None):
        """The message that blocks the shell command COMMAND, or None. CWD is a directory or a list of them."""
        if scope is None:
            self.cwd = cwd if isinstance(cwd, str) else None
            scope = Scope(list(cwd) if isinstance(cwd, list) else [cwd or os.getcwd()], line=command)
        cmds = [c.like(env=scope.env + c.env, wrappers=scope.wrappers + c.wrappers) for c in simple_commands(command)]
        # if, while, for, case, { }, a function: the guard does not follow which of their commands run
        scope.compound = any(c.word in KEYWORDS or KEYWORDS & set(c.wrappers) for c in cmds)
        words, kills = set(), False
        k = 0
        while k < len(cmds):
            cmd = cmds[k]
            k += 1
            # The program that a debugger starts is checked as a command of its own
            if (start := DEBUGGER_STARTS.get(cmd.word)) and start in cmd.args:
                rest = cmd.args[cmd.args.index(start) + 1 :]
                if cmd.word == 'rr':
                    rest = [a for a in rest if not a.startswith('-')][:1] + rest[1:]
                if rest:
                    inner = split_wrappers(rest)
                    cmds.append(cmd.like(env=cmd.env + inner.env, wrappers=cmd.wrappers + [cmd.word] + inner.wrappers,
                                         chdirs=cmd.chdirs + inner.chdirs, word=inner.word, args=inner.args,
                                         before='(', after=')'))
            self.track_places(cmd, scope, cmds[k] if k < len(cmds) else None)
            words.add(cmd.word)
            # kill with PIDs that the shell fills in, or that xargs reads: not kill with numbers
            kills |= cmd.word == 'kill' and ('xargs' in cmd.wrappers or any('$' in a or '`' in a for a in cmd.args))
            if message := self.check_command(cmd, scope):
                return message
            self.end_chain(cmd, scope, cmds[k] if k < len(cmds) else None)
            script = shell_script(cmd)
            if script is not None:
                inner = Scope(list(scope.places), scope.state, cmd.env, cmd.wrappers, scope.variables, scope.line)
                if message := self.bash(script, scope=inner):
                    return message
        # kill $(pgrep ...), pgrep ... | xargs kill, a loop over pidof
        if words & {'pgrep', 'pidof'} and kills:
            return self.message('pgrep_kill')
        return None

    def track_places(self, cmd, scope, following=None):
        """Follow the directories a later git may run in. FOLLOWING is the next command of the line.

        Every cd, pushd, env -C, GIT_DIR and GIT_WORK_TREE adds its directory (or UNKNOWN) to scope.places.
        Nothing leaves it, because a cd may fail, run in a subshell or be undone by popd or cd -. One shape moves
        the checks instead: the chain `cd DIR && CMD && CMD...`. Its cd starts the line, or follows a ; or a
        newline. DIR is written out, or built from variables that the line set earlier. If the cd fails, the &&
        chain stops. So while the chain runs, git runs in DIR (scope.chain).
        - `cd DIR || exit` also moves the commands after it that ; or a newline joins. (A top-level return does
          not stop a bash script, so it does not count.)
        - A pipeline in the chain keeps it. Its commands run in subshells, except the last one in zsh, which
          runs in the current shell. If that one moves, the chain ends.
        - Another separator ends the chain. So do cd, pushd, popd, env -C, source, . and eval.
        - A line with if, while, for, case, { } or a function has no chain.
        The script of bash -c starts from scope.places."""
        self.track_chain(cmd, scope, following)
        self.track_variables(cmd, scope)
        targets = list(cmd.chdirs)
        if cmd.word in ('cd', 'pushd', 'popd'):
            operands = [a for a in cmd.args if not a.startswith('-') or re.fullmatch(r'-[0-9]*', a)]
            # bare pushd and popd go back to an earlier directory, which the guard does not know
            targets += operands[:1] or (['~'] if cmd.word == 'cd' else ['-'])
            scope.state['uncertain_cd'] = True
        if cmd.word == 'export' and any(a.startswith(('GIT_DIR=', 'GIT_WORK_TREE=')) for a in cmd.args):
            targets.append('$')
        places = scope.places + [resolve(place, t, scope.variables) for t in targets for place in scope.places]
        places = list(dict.fromkeys(places))
        if len(places) > 16:  # many cds: the guard stops guessing
            places = places[:16] + [UNKNOWN]
        scope.places = places

    @staticmethod
    def track_chain(cmd, scope, following):
        """Start scope.chain at a `cd DIR && ...`, or end it at a command that changes the directory, before CMD is
        checked (see track_places)."""
        operands = [a for a in cmd.args if not a.startswith('-') or re.fullmatch(r'-[0-9]*', a)]
        target = (operands[:1] or ['~'])[0] if cmd.word == 'cd' else None
        exits = following is not None and following.word == 'exit' and following.before == '||'
        if (target is not None and cmd.before in ('', ';') and (cmd.after == '&&' or (cmd.after == '||' and exits))
                and not (cmd.nested or cmd.chdirs or scope.compound) and not re.fullmatch(r'\$\{?OLDPWD\}?', target)):
            moved = [target_path(place, target, scope.variables) for place in scope.places]
            if UNKNOWN not in moved:
                scope.chain, scope.after_exit = list(dict.fromkeys(existing_dir(p) for p in moved)), False
                return
        moves = cmd.word in ('cd', 'pushd', 'popd', 'source', '.', 'eval') or cmd.chdirs
        if moves or (cmd.word == 'export' and any(a.startswith(('GIT_DIR=', 'GIT_WORK_TREE=')) for a in cmd.args)):
            scope.chain = None

    @staticmethod
    def end_chain(cmd, scope, following):
        """End scope.chain after CMD unless the separator after CMD keeps the chain going (see track_places)."""
        if scope.chain is None:
            return
        exits = following is not None and following.word == 'exit' and following.before == '||'
        if cmd.word == 'exit' and cmd.before == '||':
            scope.after_exit = cmd.after in ('', ';', '&&')
            keep = scope.after_exit
        else:
            # A pipeline keeps the chain. Its commands run in subshells, except the last one in zsh, which runs
            # in this shell. track_chain ends the chain if that one moves.
            keep = cmd.after in ('&&', '|', '|&') or (cmd.word == 'cd' and cmd.after == '||' and exits)
            keep = keep or (scope.after_exit and cmd.after in ('', ';'))
        if not keep:
            scope.chain, scope.after_exit = None, False

    @staticmethod
    def track_variables(cmd, scope):
        """Record a plain assignment (NAME=value alone, or after export, declare, local, readonly or typeset), with
        the variables in its value expanded. A value that the guard cannot expand is unknown (None). These also
        make the variable unknown:
        - an assignment that may run or not (after && or ||, in a subshell, in an if), and NAME+=value;
        - declare, typeset, local or export with an option (-n makes a reference, for example);
        - an assignment to a read-only name (the shell stops the line there);
        - read, unset, mapfile, getopts, printf -v, let, and ${NAME:=value} of NAME;
        - eval, source and . (every variable)."""
        name_re = r'[A-Za-z_][A-Za-z0-9_]*'
        assignments = []
        if not cmd.word:
            assignments = [(c[1], None if len(c) > 3 else c[2]) for c in cmd.env[len(scope.env) :] if c[0] == 'set']
        elif cmd.word in ('export', 'declare', 'local', 'readonly', 'typeset'):
            flags = ''.join(a[1:] for a in cmd.args if a[:1] in '-+' and len(a) > 1)
            named = [(re.match(name_re, a).group(0), a) for a in cmd.args if re.match(name_re + r'(\+?=|$)', a)]
            for name, word in named:
                if '=' not in word and not flags:  # export NAME keeps the value
                    continue
                plain = '=' in word and not word.split('=', 1)[0].endswith('+') and not flags
                assignments.append((name, word.split('=', 1)[1] if plain else None))
            if cmd.word == 'readonly' or 'r' in flags:
                scope.readonly.update(name for name, _word in named)
        elif cmd.word in ('read', 'unset', 'mapfile', 'readarray', 'getopts', 'printf'):
            assignments = [(a, None) for a in cmd.args if re.fullmatch(name_re, a)]
        elif cmd.word == 'let':
            assignments = [(m.group(0), None) for a in cmd.args if (m := re.match(name_re, a))]
        elif cmd.word in ('eval', 'source', '.'):
            scope.variables = dict.fromkeys(scope.variables)
        words = [cmd.word, *cmd.args, *(str(c[2]) for c in cmd.env if c[0] == 'set')]
        assignments += [(m, None) for w in words for m in re.findall(r'\$\{(%s):?=' % name_re, w)]
        sure = cmd.before in ('', ';') and cmd.after in ('', ';', '&&') and not (cmd.nested or scope.compound)
        for name, value in assignments:
            known = sure and value is not None and name not in scope.readonly
            scope.variables[name] = expand(value, scope.variables) if known else None

    def check_command(self, cmd, scope):
        word, args = cmd.word, cmd.args
        if word in KILL_BY_NAME:
            return self.message('pkill')
        if word in PRIVILEGED or PRIVILEGED & set(cmd.wrappers):
            return self.message('sudo')
        if self.is_install(cmd):
            return self.message('install')
        places = scope.chain if scope.chain is not None else scope.places
        if word == 'git' and (message := self.check_git(args, places, scope)):
            return message
        if word == 'gh' and self.unlabeled_workspace_issue(args, scope.places):
            return self.message('issue_labels')
        check = getattr(self.repo, 'check', None)
        if check and (message := check(cmd, self, scope)):
            return message
        if self.is_unslotted_build(cmd, scope):
            return self.message('run_slot')
        return None

    def unlabeled_workspace_issue(self, args, places):
        """Whether gh issue create makes a workspace issue without a repo label and a type label. The target is -R
        or --repo, or else the checkout the command runs in. --web opens the issue form, which asks for them."""
        if args[:2] != ['issue', 'create'] or '--web' in args or '-w' in args:
            return False
        repo, labels = None, []
        for k, a in enumerate(args):
            value = args[k + 1] if k + 1 < len(args) else ''
            if a in ('-R', '--repo'):
                repo = value
            elif a.startswith('--repo='):
                repo = a.split('=', 1)[1]
            elif a in ('-l', '--label'):
                labels += value.split(',')
            elif a.startswith('--label='):
                labels += a.split('=', 1)[1].split(',')
        if repo is not None:
            if repo.rstrip('/').split('/')[-1] != 'workspace':
                return False
        elif not any(place != UNKNOWN and os.path.basename(toplevel(place) or '') == 'workspace' for place in places):
            return False
        labels = [label.strip() for label in labels]
        has_repo = any(label.startswith('repo: ') for label in labels)
        has_type = any(label in ISSUE_TYPES for label in labels)
        return not (has_repo and has_type)

    def temporary_destination(self, cmd):
        """Whether an install goes into a temporary directory: DESTDIR on the command itself, or --prefix,
        -DCMAKE_INSTALL_PREFIX, under /tmp or /var/tmp."""
        if under_tmp(environment(cmd.env).get('DESTDIR')):
            return True
        prefix = None
        for k, a in enumerate(cmd.args):
            if a == '--prefix' and k + 1 < len(cmd.args):
                prefix = cmd.args[k + 1]
            elif a.startswith('--prefix='):
                prefix = a.split('=', 1)[1]
            elif m := re.match(r'^-DCMAKE_INSTALL_PREFIX(:\w+)?=(.*)$', a):
                prefix = m.group(2)
            elif a.startswith('DESTDIR=') and cmd.word in ('make', 'gmake', 'ninja'):
                prefix = a[len('DESTDIR=') :]
        return under_tmp(prefix)

    def is_install(self, cmd):
        """Whether the command installs the build outside a temporary directory, or uninstalls it: cmake --install,
        an install or uninstall target of cmake --build, ninja or make, or cmake -P cmake_install.cmake."""
        word, args = cmd.word, cmd.args
        if word == 'cmake':
            targets = [args[k + 1] for k, a in enumerate(args[:-1]) if a in ('--target', '-t')]
            targets += [a.split('=', 1)[1] for a in args if a.startswith('--target=')]
            if 'uninstall' in targets:
                return True
            installs = ('--install' in args
                        or '-P' in args and any(os.path.basename(a) == 'cmake_install.cmake' for a in args)
                        or any(INSTALL_TARGET.match(t) for t in targets))
            return installs and not self.temporary_destination(cmd)
        if word in ('ninja', 'make', 'gmake'):
            if 'uninstall' in args:
                return True
            return any(INSTALL_TARGET.match(a) for a in args) and not self.temporary_destination(cmd)
        return False

    def is_unslotted_build(self, cmd, scope):
        """Whether the command runs a build or test outside workspace/tools/run-slot."""
        if 'run-slot' in cmd.wrappers or scope.in_run_slot:
            return False
        word, args = cmd.word, cmd.args
        if word == 'cmake':
            before_dd = args[: args.index('--')] if '--' in args else args
            if '--build' not in before_dd and '--workflow' not in before_dd:
                return False
            if any(a in ('-h', '--help', '--version', '--list-presets') or a.startswith('--list-presets=')
                   for a in before_dd):
                return False
            if ('--build' in before_dd and '--workflow' not in before_dd and '--clean-first' not in before_dd
                    and self.temporary_destination(cmd)):
                targets, k = [], 0
                while k < len(before_dd):
                    a = before_dd[k]
                    if a in ('--target', '-t'):
                        k += 1
                        while k < len(before_dd) and not before_dd[k].startswith('-'):
                            targets.append(before_dd[k])
                            k += 1
                        continue
                    if a.startswith('--target='):
                        targets.append(a.split('=', 1)[1])
                    k += 1
                if targets and all(INSTALL_TARGET.match(t) for t in targets):
                    return False
            return True
        if word == 'ctest':
            return not any(a in ('-h', '--help', '--version', '-N', '--show-only', '--list-presets')
                           or a.startswith(('--show-only=', '--list-presets=')) for a in args)
        if word == 'ninja':
            targets, k = [], 0
            while k < len(args):
                a = args[k]
                if a == '--':
                    targets += args[k + 1 :]
                    break
                if a in ('-h', '--help', '--version', '--dry-run'):
                    return False
                if a == '-t':
                    return (args[k + 1] if k + 1 < len(args) else '') not in NINJA_QUERY_TOOLS
                if a.startswith('-t') and len(a) > 2:
                    return a[2:] not in NINJA_QUERY_TOOLS
                if a in NINJA_VALUE_OPTS:
                    k += 2
                    continue
                if a.startswith('-') and not a.startswith('--') and a != '-':
                    flags = a[1:]
                    for idx, ch in enumerate(flags):
                        if ch == 't':
                            tool = flags[idx + 1 :] or (args[k + 1] if k + 1 < len(args) else '')
                            return tool not in NINJA_QUERY_TOOLS
                        if ch in 'Cfjkldw':
                            if idx == len(flags) - 1:
                                k += 1
                            break
                        if ch in ('h', 'n'):
                            return False
                elif not a.startswith('-'):
                    targets.append(a)
                k += 1
            return not (targets and all(INSTALL_TARGET.match(t) for t in targets) and self.temporary_destination(cmd))
        if word in ('make', 'gmake'):
            targets, k = [], 0
            while k < len(args):
                a = args[k]
                if a == '--':
                    targets += [t for t in args[k + 1 :] if '=' not in t]
                    break
                if a in MAKE_DRY_LONG:
                    return False
                if a in MAKE_VALUE_OPTS:
                    k += 2
                    continue
                if a in MAKE_OPTIONAL_NUM_OPTS:
                    k += 2 if k + 1 < len(args) and re.fullmatch(r'[\d.]+', args[k + 1]) else 1
                    continue
                if a.startswith('-') and not a.startswith('--') and a != '-':
                    flags = a[1:]
                    for idx, ch in enumerate(flags):
                        if ch in 'CEfIoW':
                            if idx == len(flags) - 1:
                                k += 1
                            break
                        if ch in 'jl':
                            if idx == len(flags) - 1 and k + 1 < len(args) and re.fullmatch(r'[\d.]+', args[k + 1]):
                                k += 1
                            break
                        if ch == 'O':
                            break
                        if ch in 'hvnq':
                            return False
                elif not a.startswith('-') and '=' not in a:
                    targets.append(a)
                k += 1
            return not (targets and all(INSTALL_TARGET.match(t) for t in targets) and self.temporary_destination(cmd))
        return False

    def check_git(self, args, places, scope=None):
        sub, rest = git_subcommand(args)
        variables = scope.variables if scope else None
        directories = [git_directory(args, place, variables) for place in places]
        if sub in GIT_WRITES:
            for d in directories:
                if d is not UNKNOWN and (name := self.sibling(d)):
                    return self.message('sibling', path=d, name=name)
        to_main = sub in ('switch', 'checkout') and [a for a in rest if not a.startswith('-')] == ['main']
        if sub in MAIN_CHECKOUT_WRITES and not to_main:
            for d in directories:
                if d is not UNKNOWN and (shared := suite_main_checkout(d)):
                    message = self.message('main_checkout', name=shared[0], top=shared[1])
                    if scope and scope.chain is None and scope.state.get('uncertain_cd'):
                        message += ' ' + self.message('uncertain_cd')
                    return message
        if sub in ('add', 'stage'):
            paths, broad, force, unwritten = [], False, False, False
            nul = '--pathspec-file-nul' in rest
            for k, a in enumerate(rest):
                if a == '--':
                    paths += rest[k + 1 :]
                    break
                if a == '--pathspec-from-file' or a.startswith('--pathspec-from-file='):
                    listed = self.pathspec_file(a, rest[k + 1] if k + 1 < len(rest) else '', directories, nul,
                                                scope.line if scope else '')
                    broad |= listed is None
                    unwritten |= listed is UNKNOWN
                    paths += listed if isinstance(listed, list) else []
                elif a.startswith('-'):
                    force |= a == '--force' or 'f' in short_flags(a)
                    broad |= a in ('--all', '--update', '--no-ignore-removal')
                    broad |= 'A' in short_flags(a) or 'u' in short_flags(a)
                elif k and rest[k - 1] == '--pathspec-from-file':
                    continue
                else:
                    paths.append(a)
            if unwritten:
                return self.message('pathspec_file')
            if force or any(self.config['local_regex'].search(p) for p in paths):
                return self.message('local')
            if broad or any(p in ('.', './', '..', '*', ':', ':/') or p.startswith((':/', ':(')) for p in paths):
                return self.message('broad')
        elif sub == 'commit':
            k = 0
            while k < len(rest) and rest[k] != '--':
                a = rest[k]
                k += 1
                if a == '--all':
                    return self.message('broad')
                for n, ch in enumerate(short_flags(a)):
                    if ch == 'a':
                        return self.message('broad')
                    if ch in 'mFCct':  # takes a value: the rest of the word, or the next word
                        k += n == len(a) - 2
                        break
        elif sub == 'push':
            for a in rest:
                # --force-with-lease (and --force-if-includes) updates a pull request branch after a rebase. It is
                # refused when the branch moved since the last fetch, so it cannot drop another push.
                lease = a.startswith(('--force-with-lease', '--force-if-includes'))
                if (a.startswith(('--force', '--mirror')) and not lease) or 'f' in short_flags(a) or a.startswith('+'):
                    return self.message('push')
            return self.pushes_main(rest, directories)
        return None

    @staticmethod
    def pathspec_file(option, following, directories, nul, line=''):
        """The paths that `git add --pathspec-from-file=FILE` reads, so that they get the checks of paths on the
        command line.

        None (broad) when the guard cannot read them. FILE is - (standard input), a $VAR or not a regular file
        (/dev/stdin, a FIFO). Or git may run in more than one directory, or in one the guard cannot tell. Or the
        file is larger than the guard reads, or a line in it is quoted (git unquotes it).

        UNKNOWN when FILE does not exist yet, or when another word of the command LINE names it. The guard
        reads the file before the line runs, and a line that names it may write it (> FILE, tee, cp, mv,
        sort -o). The text of a here-document and the message of -m or --message do not count."""
        name = option.split('=', 1)[1] if '=' in option else following
        if not name or name == '-' or '$' in name:
            return None
        if mentions(line, os.path.basename(name.rstrip('/')) or name) > 1:
            return UNKNOWN
        if not os.path.isabs(name):
            known = list(dict.fromkeys(d for d in directories if d is not UNKNOWN))
            if len(known) != 1 or UNKNOWN in directories:
                return None
            name = os.path.join(known[0], name)
        name = os.path.abspath(name)
        if not os.path.lexists(name):
            return UNKNOWN
        if not os.path.isfile(name) or os.path.getsize(name) > PATHSPEC_FILE_LIMIT:
            return None
        try:
            with open(name, encoding='utf-8', errors='replace') as f:
                text = f.read(PATHSPEC_FILE_LIMIT + 1)
        except OSError:
            return UNKNOWN
        paths = [p.rstrip('\r') for p in text.split('\0' if nul else '\n') if p.strip()]
        if len(text) > PATHSPEC_FILE_LIMIT or (not nul and any(p.lstrip().startswith('"') for p in paths)):
            return None
        return paths

    def pushes_main(self, rest, directories):
        """The refusal for `git push ARGS`, if it can update main: a refspec whose destination is main, --all, or no
        refspec (push.default then pushes the current branch) while main is checked out in any directory the
        command may run git in. A directory the guard cannot resolve counts as main for HEAD and the current
        branch."""

        def current_is_main():
            if any(d is UNKNOWN for d in directories):
                return self.message('push_unknown')
            return self.message('push_main') if any(current_branch(d) == 'main' for d in directories) else None

        words, k = [], 0
        while k < len(rest):
            a = rest[k]
            k += 1
            if a in ('--all', '--branches'):
                return self.message('push_main')
            if a in ('-o', '--push-option', '--repo', '--receive-pack', '--exec'):
                k += 1
            elif not a.startswith('-'):
                words.append(a)
        refspecs = words[1:]
        if not refspecs:
            return current_is_main()
        for spec in refspecs:
            dst = spec.split(':', 1)[1] if ':' in spec else spec
            if dst in ('HEAD', '@') or '$' in dst:  # $(git branch --show-current) is the current branch
                if message := current_is_main():
                    return message
            elif dst.removeprefix('refs/').removeprefix('heads/') == 'main':
                return self.message('push_main')
        return None
