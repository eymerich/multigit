#    Copyright (c) 2019-2023 IDEMIA
#    Author: IDEMIA (Philippe Fremy, Florent Oulieres)
# 
#     Licensed under the Apache License, Version 2.0 (the "License");
#     you may not use this file except in compliance with the License.
#     You may obtain a copy of the License at
# 
#         http://www.apache.org/licenses/LICENSE-2.0
# 
#     Unless required by applicable law or agreed to in writing, software
#     distributed under the License is distributed on an "AS IS" BASIS,
#     WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#     See the License for the specific language governing permissions and
#     limitations under the License.
#

'''Tests for "Fetch and update base branch" (git fetch origin <remote branch>:<local branch>).'''

import unittest, tempfile, shutil, pathlib

from multigit import init_logging
import src.mg_tools
from src.mg_repo_info import MgRepoInfo

init_logging(run_from_tests=True, debug_activated=False)

AUTHOR_NAME = 'philou'
AUTHOR_EMAIL = 'phil_tests@github'

DEFAULT_BRANCH_NAME = 'main'


def git_exec(*args: str, gitdir: str = '') -> str:
    '''Run git and return its output'''
    if gitdir:
        args = ('-C', gitdir) + args
    return src.mg_tools.ExecGit.exec_blocking(list(args), '', allow_errors=True)


def git_init_repo(p: pathlib.Path) -> None:
    git_exec('init', '-b', DEFAULT_BRANCH_NAME, str(p))
    git_exec('config', 'user.email', AUTHOR_EMAIL, gitdir=str(p))
    git_exec('config', 'user.name', AUTHOR_NAME, gitdir=str(p))


def git_commit_file(p: pathlib.Path, fname: str, msg: str) -> None:
    (p / fname).write_text(msg + '\n')
    git_exec('add', fname, gitdir=str(p))
    git_exec('commit', '-m', msg, gitdir=str(p))


def git_rev(p: pathlib.Path, ref: str) -> str:
    '''Return the sha1 pointed by ref, in dir p'''
    return git_exec('rev-parse', ref, gitdir=str(p)).strip()


class TestFetchUpdateRef(unittest.TestCase):
    '''Test the command sequence updating the base branch from the remote.'''

    def setUp(self) -> None:
        self.tmpdir = pathlib.Path(tempfile.mkdtemp(prefix='multigit_fetchref_'))
        self.origin = self.tmpdir / 'origin'
        self.origin.mkdir()
        self.repo = self.tmpdir / 'repo'
        git_init_repo(self.origin)

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmpdir), ignore_errors=True)

    def makeRepoInfo(self) -> MgRepoInfo:
        repoInfo = MgRepoInfo(str(self.repo), str(self.repo))
        repoInfo.force_blocking_git = True
        return repoInfo

    def clone(self) -> MgRepoInfo:
        '''Create an origin with main and dev consuming commits, and clone it'''
        git_commit_file(self.origin, 'f1', 'commit1')
        git_exec('checkout', '-b', 'dev', gitdir=str(self.origin))
        git_commit_file(self.origin, 'f2', 'commit2')

        git_exec('clone', str(self.origin), str(self.repo))
        # put the clone on dev like a developer working on the base branch
        git_exec('checkout', 'dev', gitdir=str(self.repo))
        return self.makeRepoInfo().refresh()

    def runCommands(self, cmds) -> None:
        '''Run the command sequence returned by get_fetch_update_ref_commands()'''
        for cmd in cmds:
            git_exec(*cmd, gitdir=str(self.repo))

    def test_base_branch_is_the_local_branch(self) -> None:
        repoInfo = self.clone()
        # the clone is on dev, which tracks origin/dev: the base branch is 'dev'
        self.assertEqual(repoInfo.branch, 'dev')
        self.assertEqual(repoInfo.diff_ref_used, 'origin/dev')
        self.assertEqual(repoInfo.get_base_branch_for_fetch(), 'dev')

    def test_no_command_on_empty_repo(self) -> None:
        git_exec('init', '-b', DEFAULT_BRANCH_NAME, str(self.repo))
        repoInfo = self.makeRepoInfo().refresh()
        self.assertIsNone(repoInfo.get_base_branch_for_fetch())
        self.assertIsNone(repoInfo.get_fetch_update_ref_commands())

    def test_current_branch_uses_fast_forward(self) -> None:
        '''The most common case: the base branch is the branch checked out.

        git refuses 'fetch orig dev:dev' when dev is checked out, so a fetch + ff-only merge is used.
        '''
        repoInfo = self.clone()
        cmds = repoInfo.get_fetch_update_ref_commands()
        self.assertIsNotNone(cmds)
        # the command sequence must not fetch into the checked out branch
        self.assertFalse(any(':refs/heads/' in arg for cmd in cmds for arg in cmd))
        self.assertEqual(cmds[0][:2], ['fetch', 'origin'])
        self.assertEqual(cmds[1][:2], ['merge', '--ff-only'])

        # the remote advances: after running the commands, the local branch is up to date
        git_commit_file(self.origin, 'f3', 'commit3')
        self.runCommands(cmds)
        self.assertEqual(git_rev(self.repo, 'dev'), git_rev(self.origin, 'dev'))
        self.assertEqual(git_rev(self.repo, 'HEAD'), git_rev(self.origin, 'dev'))

    def test_current_branch_refuses_divergence(self) -> None:
        '''A fast-forward must be refused when the local branch has its own commits'''
        repoInfo = self.clone()
        cmds = repoInfo.get_fetch_update_ref_commands()
        # local commit on dev: dev and origin/dev diverge
        git_commit_file(self.repo, 'local', 'local commit')
        git_commit_file(self.origin, 'f3', 'commit3')

        localSha = git_rev(self.repo, 'dev')
        self.runCommands(cmds)  # the merge fails, that is the point
        # the local branch is untouched: no merge commit, no data loss
        self.assertEqual(git_rev(self.repo, 'dev'), localSha)

    def test_other_branch_uses_fetch_into_ref(self) -> None:
        '''When the base branch is not checked out, it is updated in place by the fetch'''
        repoInfo = self.clone()
        # work on a feature branch whose base branch is dev
        git_exec('checkout', '-b', 'feature', gitdir=str(self.repo))
        git_commit_file(self.repo, 'feat', 'feature commit')
        repoInfo.refresh()
        self.assertEqual(repoInfo.branch, 'feature')
        self.assertEqual(repoInfo.get_base_branch_for_fetch(), 'dev')

        cmds = repoInfo.get_fetch_update_ref_commands()
        self.assertIsNotNone(cmds)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0][0], 'fetch')
        self.assertEqual(cmds[0][1], 'origin')
        self.assertEqual(cmds[0][2], 'dev:refs/heads/dev')

        # the remote advances on dev: the local dev is updated, feature is untouched
        git_commit_file(self.origin, 'f3', 'commit3')
        featureSha = git_rev(self.repo, 'feature')
        self.runCommands(cmds)
        self.assertEqual(git_rev(self.repo, 'dev'), git_rev(self.origin, 'dev'))
        # updating the base branch never moves the current branch
        self.assertEqual(git_rev(self.repo, 'feature'), featureSha)
        self.assertEqual(repoInfo.branch, 'feature')

    def test_refuses_divergence_when_not_checked_out(self) -> None:
        '''A non fast-forward update of a non checked out branch is refused by git'''
        repoInfo = self.clone()
        git_exec('checkout', '-b', 'feature', gitdir=str(self.repo))
        repoInfo.refresh()
        cmds = repoInfo.get_fetch_update_ref_commands()

        # local dev gets a commit, origin dev gets another one: they diverge
        git_exec('checkout', 'dev', gitdir=str(self.repo))
        git_commit_file(self.repo, 'local', 'local commit')
        devSha = git_rev(self.repo, 'dev')
        git_exec('checkout', 'feature', gitdir=str(self.repo))
        git_commit_file(self.origin, 'f3', 'commit3')

        self.runCommands(cmds)  # the fetch is rejected, that is the point
        self.assertEqual(git_rev(self.repo, 'dev'), devSha)

    def test_user_chosen_base_branch(self) -> None:
        '''The base branch follows the reference branch chosen in the diff dialog'''
        repoInfo = self.clone()
        git_exec('checkout', '-b', 'feature', gitdir=str(self.repo))
        repoInfo.refresh()
        self.assertEqual(repoInfo.get_base_branch_for_fetch(), 'dev')

        # pin another existing local branch as the reference: the base branch to update follows it
        git_exec('branch', 'release', gitdir=str(self.repo))
        repoInfo.set_diff_ref('release')
        repoInfo.refresh()
        self.assertEqual(repoInfo.get_base_branch_for_fetch(), 'release')
        cmds = repoInfo.get_fetch_update_ref_commands()
        self.assertEqual(cmds, [['fetch', 'origin', 'release:refs/heads/release']])

    def test_branch_chosen_by_user_but_missing_locally(self) -> None:
        '''A reference which only exists on the remote is not a local base branch'''
        repoInfo = self.clone()
        # create a branch on origin only, without fetching it locally
        git_commit_file(self.origin, 'f4', 'commit4')
        git_exec('branch', 'origin_only', gitdir=str(self.origin))

        repoInfo.set_diff_ref('origin_only')
        repoInfo.refresh()
        self.assertIsNone(repoInfo.get_base_branch_for_fetch())
        self.assertIsNone(repoInfo.get_fetch_update_ref_commands())

    def test_detached_head(self) -> None:
        '''No base branch when HEAD is detached: there is no current branch'''
        repoInfo = self.clone()
        git_exec('checkout', '--detach', 'HEAD~0', gitdir=str(self.repo))
        repoInfo.refresh()
        self.assertEqual(repoInfo.branch, '')
        # the base branch is still known (it does not depend on the current branch)
        self.assertEqual(repoInfo.get_base_branch_for_fetch(), 'dev')


if __name__ == '__main__':
    unittest.main()
