"""Trusted-host Git transport. Builds commits in a disposable bare repository."""
import hashlib
import os
from pathlib import PurePosixPath
import re
import subprocess
from tempfile import TemporaryDirectory

from .human import canonical


class GitPushAdapter:
    def __init__(self, repository, branch, base_branch='main'):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
            raise ValueError('Expected GitHub owner/repository')
        self.repository = repository
        self.remote = 'git@github.com:' + repository + '.git'
        for value in (branch, base_branch):
            if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./-]{0,150}', value)
                    or '..' in value or '@{' in value or '//' in value
                    or value.endswith(('/', '.', '.lock'))):
                raise ValueError('Invalid branch')
        if branch in ('main', 'master') or branch == base_branch:
            raise ValueError('Configure a dedicated test branch distinct from the base branch')
        self.branch, self.base_branch = branch, base_branch

    @property
    def description(self):
        return ('github_push writes exactly one Markdown/text document to '
                + self.repository + ' branch ' + self.branch
                + '. target is a repository-relative .md/.txt path; content is the complete document. '
                'Requires explicit human approval. Include source URLs in the document.')

    def _git(self, *args, cwd=None, data=None, extra_env=None, preserve_output=False):
        # Avoid inherited GIT_DIR, index, alternate objects, injected config or prompts.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith('GIT_')}
        env.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
                   GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=15',
                   GIT_AUTHOR_NAME='ARIN5202 approved agent',
                   GIT_AUTHOR_EMAIL='arin5202-agent@example.invalid',
                   GIT_COMMITTER_NAME='ARIN5202 approved agent',
                   GIT_COMMITTER_EMAIL='arin5202-agent@example.invalid')
        env.update(extra_env or {})
        result = subprocess.run(
            ['git', *(['--git-dir=' + str(cwd)] if cwd is not None else []),
             '-c', 'core.hooksPath=' + os.devnull, '-c', 'commit.gpgSign=false',
             '-c', 'protocol.file.allow=never', *args],
            cwd=cwd, input=data.encode('utf-8') if data is not None else None,
            capture_output=True, timeout=90, env=env)
        if result.returncode:
            # Raw Git stderr may contain local paths/auth-helper diagnostics.
            diagnostic = result.stderr.decode('utf-8', errors='replace').lower()
            reason = 'verify host authentication and remote state'
            for marker, explanation in (
                    ('host key verification failed',
                     'SSH host key verification failed; verify GitHub host fingerprints through an '
                     'official channel before configuring trust; do not disable host verification'),
                    ('permission denied (publickey)',
                     'SSH public-key authentication failed; configure an authorized host SSH key/agent; '
                     'HTTPS Git credentials do not authenticate this SSH transport'),
                    ('could not resolve hostname', 'Remote host name resolution failed'),
                    ('could not resolve host:', 'Remote host name resolution failed'),
                    ('connection timed out', 'Remote connection timed out'),
                    ('connection refused', 'Remote connection was refused')):
                if marker in diagnostic:
                    reason = explanation
                    break
            raise RuntimeError('Git %s failed; %s. No automatic retry. '
                               'Remote outcome may be unknown after a write; verify the remote before retrying.'
                               % (args[0], reason))
        output = result.stdout.decode('utf-8')
        return output if preserve_output else output.strip()

    def refs(self):
        lines = self._git('ls-remote', '--heads', self.remote,
                          'refs/heads/' + self.branch, 'refs/heads/' + self.base_branch)
        values = {}
        for line in lines.splitlines():
            sha, ref = line.split()
            if not re.fullmatch(r'[0-9a-f]{40,64}', sha):
                raise ValueError('Invalid remote commit ID')
            values[ref] = sha
        return values

    def _validate(self, target, content):
        if (not isinstance(target, str) or len(target) > 200
                or not re.fullmatch(r'[A-Za-z0-9_./-]+', target)
                or any(p in ('', '.', '..') or p.lower() == '.git' for p in target.split('/'))
                or PurePosixPath(target).suffix not in ('.md', '.txt')):
            raise ValueError('Expected a safe repository-relative .md/.txt path')
        if not isinstance(content, str) or not content.strip() or len(content) > 24000:
            raise ValueError('Expected full document text, up to 24000 characters')

    def prepare(self, role, target, content, execution):
        self._validate(target, content)
        refs = self.refs()
        old = refs.get('refs/heads/' + self.branch)
        base = old or refs.get('refs/heads/' + self.base_branch)
        if not base:
            raise ValueError('Configured base branch does not exist')
        return {'repository': self.repository, 'branch': self.branch, 'path': target,
                'expected_old_commit': old, 'parent_commit': base,
                'base_branch': self.base_branch, 'content': content,
                'content_sha256': hashlib.sha256(content.encode()).hexdigest()}

    def execute(self, role, target, content, prepared, execution):
        self._validate(target, content)
        # Pure binding check; gateway has already consumed the approval.
        bound = {**prepared, 'repository': self.repository, 'branch': self.branch,
                 'base_branch': self.base_branch, 'path': target, 'content': content,
                 'content_sha256': hashlib.sha256(content.encode()).hexdigest()}
        if canonical(bound) != canonical(prepared):
            raise ValueError('Approved configuration/content changed')
        parent = prepared['parent_commit']
        old = prepared['expected_old_commit']
        if not re.fullmatch(r'[0-9a-f]{40,64}', parent) or (old is not None and old != parent):
            raise ValueError('Invalid approved parent')
        with TemporaryDirectory(prefix='arin-git-') as directory:
            self._git('init', '--bare', directory)
            # No working tree, hooks, project code or credential mounts are involved.
            self._git('fetch', '--no-tags', '--depth=1', self.remote, parent, cwd=directory)
            self._git('read-tree', parent, cwd=directory)
            ancestors = PurePosixPath(target).parents
            for ancestor in ancestors:
                if str(ancestor) == '.':
                    continue
                entry = self._git('ls-tree', parent, '--', str(ancestor), cwd=directory)
                if entry and not entry.startswith('040000 tree '):
                    raise ValueError('Document parent is not a tree')
            entry = self._git('ls-tree', parent, '--', target, cwd=directory)
            if entry and not entry.startswith(('100644 blob ', '100755 blob ')):
                raise ValueError('Target is not a regular file')
            blob = self._git('hash-object', '-w', '--stdin', cwd=directory, data=content)
            self._git('update-index', '--add', '--cacheinfo', '100644', blob, target, cwd=directory)
            tree = self._git('write-tree', cwd=directory)
            commit = self._git('commit-tree', tree, '-p', parent, cwd=directory,
                               data='Publish approved research summary\n')
            ref = 'refs/heads/' + self.branch
            # Explicit old SHA (or empty for absent branch), checked by remote receive-pack.
            # New commit always descends from the approved parent; no history rewrite.
            self._git('push', '--porcelain', '--atomic',
                      '--force-with-lease=' + ref + ':' + (old or ''),
                      self.remote, commit + ':' + ref, cwd=directory)
            return {'repository': self.repository, 'branch': self.branch,
                    'commit': commit, 'parent': parent, 'path': target,
                    'content_sha256': prepared['content_sha256'],
                    'url': 'https://github.com/' + self.repository + '/commit/' + commit}


def configured_adapters():
    repository = os.environ.get('ARIN5202_GITHUB_REPO')
    branch = os.environ.get('ARIN5202_GITHUB_BRANCH')
    if bool(repository) != bool(branch):
        raise ValueError('Set both ARIN5202_GITHUB_REPO and ARIN5202_GITHUB_BRANCH')
    return ({'github_push': GitPushAdapter(repository, branch,
             os.environ.get('ARIN5202_GITHUB_BASE', 'main'))} if repository else {})
