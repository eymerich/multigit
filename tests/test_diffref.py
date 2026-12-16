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

'''Tests for the delta of commits versus the reference branch (Diff column)'''

import unittest, tempfile, shutil, pathlib, os

from multigit import init_logging
import src.mg_tools
from src.mg_const import MSG_DIFF_REF_NOT_FOUND, MSG_DIFF_NO_BRANCH, MSG_DIFF_NO_REF
from src.mg_repo_info import MgRepoInfo, DiffState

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


class TestDiffRef(unittest.TestCase):
    '''Test the computation of the delta of commits between the current branch and a reference branch.'''

    def setUp(self) -> None:
        self.tmpdir = pathlib.Path(tempfile.mkdtemp(prefix='multigit_diffref_'))
        self.repo = self.tmpdir / 'repo'
        self.repo.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(str(self.tmpdir), ignore_errors=True)

    def makeRepoInfo(self) -> MgRepoInfo:
        '''Create a repo info and force blocking git calls'''
        repoInfo = MgRepoInfo(str(self.repo), str(self.repo))
        repoInfo.force_blocking_git = True
        return repoInfo

    def test_no_diff_on_empty_repo(self) -> None:
        git_init_repo(self.repo)
        repoInfo = self.makeRepoInfo().refresh()
        # an empty repo has no branch: no diff can be computed
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_BRANCH)

    def test_auto_detect_main(self) -> None:
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')

        git_exec('checkout', '-b', 'feature', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')
        git_commit_file(self.repo, 'f3', 'commit3')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.branch, 'feature')
        # no upstream branch: auto-detection falls back on the well-known branch names
        self.assertTrue(repoInfo.diff_ref_auto_detected())
        self.assertEqual(repoInfo.diff_ref_used, DEFAULT_BRANCH_NAME)
        self.assertEqual(repoInfo.diff_ahead, 2)
        self.assertEqual(repoInfo.diff_behind, 0)
        self.assertEqual(repoInfo.diff_summary_text(), 'main: 2 ahead')

    def test_auto_detect_upstream(self) -> None:
        # clone a repo so that the branch has an upstream branch
        origin = self.tmpdir / 'origin'
        origin.mkdir()
        git_init_repo(origin)
        git_commit_file(origin, 'f1', 'commit1')
        git_exec('clone', str(origin), str(self.repo))

        git_commit_file(self.repo, 'f2', 'commit2')
        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'origin/main')
        self.assertEqual(repoInfo.diff_ahead, 1)
        self.assertEqual(repoInfo.diff_summary_text(), 'origin/main: 1 ahead')

        # commit on the origin: the current branch is now behind
        git_commit_file(origin, 'f3', 'commit3')
        git_exec('fetch', gitdir=str(self.repo))
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_ahead, 1)
        self.assertEqual(repoInfo.diff_behind, 1)
        self.assertEqual(repoInfo.diff_summary_text(), 'origin/main: 1 ahead / 1 behind')

    def test_user_chosen_reference(self) -> None:
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        # 'base2' is created from main, so main is the auto-detected reference of base2
        git_exec('checkout', '-b', 'base2', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_summary_text(), 'main: 1 ahead')

        # go back on main with an extra commit: 'base2' is a SIBLING of main (it has commit2 which
        # main does not have), so it must not be auto-detected as the reference of main
        git_exec('checkout', DEFAULT_BRANCH_NAME, gitdir=str(self.repo))
        git_commit_file(self.repo, 'f3', 'commit3')
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_ref_used, '')
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_REF)

        # but the user can still choose it explicitly: main is 1 ahead / 1 behind base2
        repoInfo.set_diff_ref('base2')
        repoInfo.refresh()
        self.assertFalse(repoInfo.diff_ref_auto_detected())
        self.assertEqual(repoInfo.diff_ref_used, 'base2')
        self.assertEqual(repoInfo.diff_ahead, 1)
        self.assertEqual(repoInfo.diff_behind, 1)
        self.assertEqual(repoInfo.diff_summary_text(), 'base2: 1 ahead / 1 behind')

        # going back to auto-detection
        repoInfo.set_diff_ref(None)
        repoInfo.refresh()
        self.assertTrue(repoInfo.diff_ref_auto_detected())
        self.assertEqual(repoInfo.diff_ref_used, '')

    def test_reference_is_reset_on_branch_change(self) -> None:
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('checkout', '-b', 'feature', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        repoInfo.set_diff_ref('main')
        repoInfo.refresh()
        self.assertFalse(repoInfo.diff_ref_auto_detected())

        # switch to another branch: the reference branch must come back to auto-detection
        git_exec('checkout', DEFAULT_BRANCH_NAME, gitdir=str(self.repo))
        repoInfo.refresh()
        self.assertEqual(repoInfo.branch, DEFAULT_BRANCH_NAME)
        self.assertTrue(repoInfo.diff_ref_auto_detected())
        # on main, 'feature' is a child of main (it has commits main does not have): it is not a
        # valid reference for main, so auto-detection finds nothing
        self.assertEqual(repoInfo.diff_ref_used, '')
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_REF)

    def test_unknown_reference(self) -> None:
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        repoInfo = self.makeRepoInfo().refresh()

        repoInfo.set_diff_ref('this-branch-does-not-exist')
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_error, MSG_DIFF_REF_NOT_FOUND)
        self.assertIsNone(repoInfo.diff_ahead)
        # the text of the column keeps the reference branch name next to the error message
        self.assertEqual(repoInfo.diff_summary_text(),
                         'this-branch-does-not-exist: %s' % MSG_DIFF_REF_NOT_FOUND)

    def test_auto_detect_branch_not_in_default_names(self) -> None:
        '''No main / master / develop branch and no origin HEAD: detect the real base branch.'''
        git_init_repo(self.repo)
        # the repo only uses 'dev' (typical gitlab setup) and no origin at all
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(self.repo))
        git_exec('checkout', '-b', 'failed/1234-webhook', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_error, '')
        self.assertEqual(repoInfo.diff_ref_used, 'dev')
        self.assertEqual(repoInfo.diff_summary_text(), 'dev: 1 ahead')

    def test_auto_detect_uses_branch_reflog(self) -> None:
        '''When no well-known branch name exists, use the branch the current branch was created from.'''
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'integration', gitdir=str(self.repo))
        # explicitly create the feature branch from 'integration'
        git_exec('checkout', '-b', 'feature/login', 'integration', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'integration')
        self.assertEqual(repoInfo.diff_summary_text(), 'integration: 1 ahead')

    def test_auto_detect_uses_origin_head_symref(self) -> None:
        '''The branch pointed by origin/HEAD wins over the other heuristics.'''
        origin = self.tmpdir / 'origin'
        origin.mkdir()
        git_init_repo(origin)
        git_commit_file(origin, 'f1', 'commit1')

        # the default branch of the remote is 'trunk'
        git_exec('branch', '-m', DEFAULT_BRANCH_NAME, 'trunk', gitdir=str(origin))
        git_exec('clone', str(origin), str(self.repo))
        git_exec('checkout', '-b', 'mywork', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'trunk')
        self.assertEqual(repoInfo.diff_summary_text(), 'trunk: 1 ahead')

    def test_upstream_pointing_to_itself_is_not_used(self) -> None:
        """A pushed branch tracks origin/<same branch>: that must not be the reference."""
        origin = self.tmpdir / 'origin'
        origin.mkdir()
        git_init_repo(origin)
        git_commit_file(origin, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(origin))

        git_exec('clone', str(origin), str(self.repo))
        # 'git clone' only creates the default branch locally: create 'dev' from the remote one
        git_exec('checkout', '-b', 'dev', 'origin/dev', gitdir=str(self.repo))
        git_exec('checkout', '-b', 'feature/x', 'dev', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')
        # push so that the branch has an upstream pointing to itself
        git_exec('push', '-u', 'origin', 'feature/x', gitdir=str(self.repo))

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'dev')
        self.assertEqual(repoInfo.diff_summary_text(), 'dev: 1 ahead')

    def test_local_mainline_wins_over_upstream(self) -> None:
        """A local mainline branch wins over the upstream, which may be the branch itself."""
        origin = self.tmpdir / 'origin'
        origin.mkdir()
        git_init_repo(origin)
        git_commit_file(origin, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(origin))

        git_exec('clone', str(origin), str(self.repo))
        git_exec('checkout', '-b', 'feature/x', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')
        # even when the branch explicitly tracks origin/dev, the local 'main' (a mainline branch)
        # is the reference: the Diff column shows the fork delta, not the tracking delta
        git_exec('branch', '--set-upstream-to=origin/dev', gitdir=str(self.repo))

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'main')
        self.assertEqual(repoInfo.diff_summary_text(), 'main: 1 ahead')

    def test_upstream_used_when_no_other_branch(self) -> None:
        """On a branch with no local reference available, the upstream is used."""
        origin = self.tmpdir / 'origin'
        origin.mkdir()
        git_init_repo(origin)
        git_commit_file(origin, 'f1', 'commit1')

        # clone a repo whose default branch is 'dev': the local branch is 'dev' tracking origin/dev
        git_exec('branch', '-m', 'dev', gitdir=str(origin))
        git_exec('clone', str(origin), str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'origin/dev')
        self.assertEqual(repoInfo.diff_summary_text(), 'origin/dev: 1 ahead')

    def test_diverged_sibling_is_not_a_reference(self) -> None:
        """A diverged sibling branch (not an ancestor) must not be auto-detected."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'sibling', gitdir=str(self.repo))

        # sibling and main both get their own commit: they diverge
        git_exec('checkout', 'sibling', gitdir=str(self.repo))
        git_commit_file(self.repo, 'fs', 'sibling commit')
        git_exec('checkout', DEFAULT_BRANCH_NAME, gitdir=str(self.repo))
        git_commit_file(self.repo, 'fm', 'main commit')

        repoInfo = self.makeRepoInfo().refresh()
        # 'sibling' has a commit unknown to main: it is not the branch main is based on
        self.assertNotEqual(repoInfo.diff_ref_used, 'sibling')
        self.assertEqual(repoInfo.diff_ref_used, '')
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_REF)

    def test_detached_head_shows_na(self) -> None:
        """A detached HEAD (commit or tag) has no branch: the column shows n/a, not an empty cell."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_commit_file(self.repo, 'f2', 'commit2')
        git_exec('checkout', 'HEAD~1', gitdir=str(self.repo))

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.branch, '')
        self.assertEqual(repoInfo.head, 'commit %s' % repoInfo.commit_sha1[:6])
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_BRANCH)

    def test_detached_head_on_tag_shows_na(self) -> None:
        """A checkout on a tag is also a detached HEAD: the column shows n/a."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('tag', 'v1', gitdir=str(self.repo))
        git_exec('checkout', 'v1', gitdir=str(self.repo))

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.head, 'tag v1')
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_BRANCH)

    def test_fork_point_beats_remote_head(self) -> None:
        """The branch the current branch was created from wins over origin/HEAD."""
        origin = self.tmpdir / 'origin'
        origin.mkdir()
        git_init_repo(origin)
        git_commit_file(origin, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(origin))

        git_exec('clone', str(origin), str(self.repo))
        # origin/HEAD points to origin/main, but the branch is created from dev
        git_exec('checkout', '-b', 'dev', 'origin/dev', gitdir=str(self.repo))
        git_exec('checkout', '-b', 'feature/x', 'dev', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_ref_used, 'dev')
        self.assertEqual(repoInfo.diff_summary_text(), 'dev: 1 ahead')

    def test_stale_async_result_is_dropped(self) -> None:
        """
        git runs asynchronously: an answer for a previous reference may arrive after the current
        one. It must be discarded, else the column shows a wrong count.
        """
        repoInfo = MgRepoInfo(str(self.repo), str(self.repo))

        # capture the callbacks instead of running git
        pending = []
        def fake_async(args, cb, allow_errors=False):
            pending.append((args[3].split('...')[0], cb))
        repoInfo.git_exec_async_here = fake_async   # type: ignore[method-assign]

        repoInfo.diff_ref_used = 'OLD'
        repoInfo._fill_diff_counts(lambda: None)
        repoInfo.diff_ref_used = 'NEW'
        repoInfo._fill_diff_counts(lambda: None)

        (_, cbOld), (_, cbNew) = pending
        # the new computation answers first...
        cbNew(repoInfo.name, 0, '0\t3\n')
        self.assertEqual(repoInfo.diff_summary_text(), 'NEW: 3 ahead')

        # ...then the stale one lands: it must be ignored
        cbOld(repoInfo.name, 0, '0\t99\n')
        self.assertEqual(repoInfo.diff_ahead, 3)
        self.assertEqual(repoInfo.diff_summary_text(), 'NEW: 3 ahead')

    def test_properties_dialog_values_are_filled(self) -> None:
        """The properties dialog must display the diff, not an empty field: it needs a blocking call."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(self.repo))
        git_exec('checkout', '-b', 'feat', 'dev', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        # simulate the real (asynchronous) application mode
        repoInfo.force_blocking_git = False
        repoInfo._clear_diff()

        # the blocking entry point used by the dialog: values must be available right after
        repoInfo.ensure_diff_info_blocking()
        self.assertEqual(repoInfo.diff_summary_text(), 'dev: 1 ahead')
        self.assertEqual(repoInfo.diff_ref_used, 'dev')

    def test_dialog_branch_list_is_fresh(self) -> None:
        """The dialog must show branches created since the list was last read."""
        from PySide6.QtWidgets import QApplication
        from src.mg_dialog_git_diff_ref import MgDialogGitDiffReferenceBranch

        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(self.repo))

        repoInfo = self.makeRepoInfo().refresh()
        app = QApplication.instance() or QApplication([])   # noqa: F841

        dlg = MgDialogGitDiffReferenceBranch(None, repoInfo)
        entries = [dlg.comboBoxBranch.itemText(i) for i in range(dlg.comboBoxBranch.count())]
        self.assertIn('dev', entries)
        del dlg

        # a branch created after the first read must appear when the dialog is opened again
        git_exec('branch', 'brand-new', gitdir=str(self.repo))
        dlg = MgDialogGitDiffReferenceBranch(None, repoInfo)
        entries = [dlg.comboBoxBranch.itemText(i) for i in range(dlg.comboBoxBranch.count())]
        del dlg
        self.assertIn('brand-new', entries)

    def test_diff_state_is_tracked(self) -> None:
        """The state tells why a diff is available, independently of the displayed message."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(self.repo))
        git_exec('checkout', '-b', 'feat', 'dev', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo()
        self.assertEqual(repoInfo.diff_state, DiffState.NOT_COMPUTED)

        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_state, DiffState.OK)

        # no branch at all
        git_exec('checkout', 'HEAD~1', gitdir=str(self.repo))
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_state, DiffState.NO_BRANCH)

    def test_diff_state_no_reference_and_not_found(self) -> None:
        """NO_REFERENCE (single branch) and REF_NOT_FOUND (bad choice) are distinct states."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.diff_state, DiffState.NO_REFERENCE)

        repoInfo.set_diff_ref('does-not-exist')
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_state, DiffState.REF_NOT_FOUND)

    def test_choice_before_first_refresh_is_kept(self) -> None:
        """A reference chosen before the very first refresh must not be discarded."""
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('branch', 'dev', gitdir=str(self.repo))
        git_exec('checkout', '-b', 'feat', 'dev', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        # fresh object: the branch is not known yet
        repoInfo = self.makeRepoInfo()
        repoInfo.set_diff_ref('dev')
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_ref, 'dev')
        self.assertEqual(repoInfo.diff_ref_used, 'dev')
        self.assertFalse(repoInfo.diff_ref_auto_detected())

    def test_single_branch_repo_has_no_reference(self) -> None:
        '''A repository with only one branch has nothing to compare with.'''
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')

        repoInfo = self.makeRepoInfo().refresh()
        self.assertEqual(repoInfo.branch, DEFAULT_BRANCH_NAME)
        self.assertEqual(repoInfo.diff_ref_used, '')
        self.assertEqual(repoInfo.diff_summary_text(), MSG_DIFF_NO_REF)

    def test_diff_ref_is_kept_across_refresh(self) -> None:
        '''The user choice is kept in memory when refreshing, even without any branch change'''
        git_init_repo(self.repo)
        git_commit_file(self.repo, 'f1', 'commit1')
        git_exec('checkout', '-b', 'feature', gitdir=str(self.repo))
        git_commit_file(self.repo, 'f2', 'commit2')

        repoInfo = self.makeRepoInfo().refresh()
        repoInfo.set_diff_ref('feature')
        repoInfo.refresh()
        repoInfo.refresh()
        self.assertEqual(repoInfo.diff_ref, 'feature')
        self.assertEqual(repoInfo.diff_ahead, 0)
        self.assertEqual(repoInfo.diff_summary_text(), 'feature: up-to-date')


if __name__ == '__main__':
    unittest.main()
