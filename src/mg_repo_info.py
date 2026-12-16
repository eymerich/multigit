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


from typing import Dict, Tuple, Optional, List, Callable, Any, Sequence
import logging, re, csv, pathlib, os, traceback, enum

from PySide6.QtCore import Signal, QObject, QCoreApplication
from PySide6.QtWidgets import QMessageBox

from src.mg_const import MSG_NO_COMMIT, MSG_REMOTE_TOPUSH_TOPULL, MSG_REMOTE_SYNCHRO_OK, MSG_REMOTE_TOPULL, \
    MSG_REMOTE_TOPUSH, MSG_REMOTE_BRANCH_GONE, MSG_LOCAL_BRANCH, SHORT_SHA1_NB_DIGITS, MSG_EMPTY_REPO, MSG_REMOTE_NA, \
    MSG_DIFF_UP_TO_DATE, MSG_DIFF_AHEAD, MSG_DIFF_BEHIND, MSG_DIFF_AHEAD_BEHIND, MSG_DIFF_REF_NOT_FOUND, \
    MSG_DIFF_NO_BRANCH, MSG_DIFF_NO_REF
from src.mg_tools import ExecGit, scan_git_dirs
from src.mg_utils import anonymise_git_url, normalize_path

logger = logging.getLogger('mg_repo_info')
dbg = logger.debug
warn = logger.warning

def dbg_var(var_name: str, var_value: str) -> None:
    logger.debug('{}="{}"'.format(var_name, var_value))

re_ahead_behind = re.compile('(ahead (?P<ahead2>\\d+), behind (?P<behind2>\\d+))|(ahead (?P<ahead>\\d+))|(behind (?P<behind>\\d+))')
def match_ahead_behind(s: str) -> Tuple[int, int]:
    '''Match a string and return the number for ahead and the number for behind
    Possible matches: "ahead 33", "behind 22", "ahead 33, behind 22"
    '''
    mo = re_ahead_behind.match(s)
    if mo is None:
        warn('No re match for match_ahead_behind("%s")' % s)
        return 0, 0
    nb_ahead, nb_behind = 0, 0
    if mo.group('ahead'):
        nb_ahead = int(mo.group('ahead'))
    elif mo.group('ahead2'):
        nb_ahead = int(mo.group('ahead2'))
    if mo.group('behind'):
        nb_behind = int(mo.group('behind'))
    elif mo.group('behind2'):
        nb_behind = int(mo.group('behind2'))
    return nb_ahead, nb_behind

hexdigits = '0123456789abcdefABCDEF'
def is_not_sha1(ref: str) -> bool:
    '''Return True is this can not be a commit SHA1 and False if this may be a SHA1 or a tag with only numbers+A-F letters'''
    if ref.isdigit():
        # only digits, no way to guess between commit and tags
        return False

    if not ref.isalnum():
        # if contains '.' or '_', this is a tag name
        return True

    non_hex_chars = [c for c in ref if not c in hexdigits]
    if len(non_hex_chars):
        return True

    # we don't know
    return False


class MultiRepo:
    '''Public fields:
    - base_path: base path for finding all contained git repositories
    - repo_dict: dictionnary mapping repo names to MgRepoInfo
    - repo_names: sorted list of repository names.
    '''
    # base_dir an base_path represent the same information in two format: the base directory
    base_path: pathlib.Path
    base_dir: str

    # to iterate over all repo names in sorted order
    repo_names: List[str]

    # to itereate  over all repos objects in sorted order
    repo_list: List['MgRepoInfo']

    # to find a repo given its name
    repo_dict: Dict[str, 'MgRepoInfo']

    def __init__(self, base_dir: str = ''):
        self.base_path = pathlib.Path(base_dir)
        dbg('MultiRepo with dir: %s, %s' % (self.base_path, self.base_path.is_dir()))
        self.base_dir = base_dir
        self.repo_dict = {}
        self.repo_list = []
        self.repo_names = []

    def isEmpty(self) -> bool:
        '''Return whether this instance has been filled or is just empty'''
        return self.base_dir == ''

    def __repr__(self) -> str:
        s = 'MultiRepo< %s >' % self.base_dir
        s += '\n\t' + '\n\t'.join( '%s: %s' % (k, v) for k,v in self.repo_dict.items())
        return s

    def __getitem__(self, item: str) -> 'MgRepoInfo':
        '''Return the MgRepoInfo object from a given repo name'''
        return self.repo_dict[item]

    def __len__(self) -> int:
        '''Return the number of repos'''
        return len(self.repo_names)

    def find_git_repos(self) -> List[str]:
        '''Return a list of git repos contained in base_dir, including base_dir itself, sorted by name'''
        dbg(f'MultiRepo.find_git_repos() - self.base_dir={self.base_dir}')
        self.repo_dict = {}
        self.repo_list = []
        self.repo_names = []
        self.base_path = pathlib.Path(self.base_dir)
        for d in scan_git_dirs(str(self.base_path)):
            repo = pathlib.Path(d).parent
            repo_name = normalize_path(repo.relative_to(self.base_path))
            self.repo_names.append(repo_name)

            repo_path = str(repo.resolve())
            repo_info = MgRepoInfo(repo_name, repo_path, repo_name)
            self.repo_dict[repo_name] = repo_info
            self.repo_list.append(repo_info)
            repo_info.repo_deleted.connect(self.slotRepoDeleted)

        self.repo_names.sort(key=lambda name: name.lower())
        self.repo_list.sort(key=lambda repo: repo.name.lower())
        dbg('Repo list:\n%s' % self.repo_names)
        return self.repo_names


    def slotRepoDeleted(self, repo_name: str) -> None:
        '''Called when one of the repo is deleted'''
        dbg('MultiRepo.slotRepoDeleted(%s)' % repo_name)
        if not repo_name in self.repo_dict:
            dbg('repo already deleted!')
            return

        repo = self.repo_dict[repo_name]
        del self.repo_names[self.repo_names.index(repo_name)]
        del self.repo_list[self.repo_list.index(repo)]
        del self.repo_dict[repo_name]


    def find_git_repos_added_removed(self) -> Tuple[List['MgRepoInfo'], List['MgRepoInfo']]:
        '''Return a tuple of:
        - new repos created since the initial scan
        - repos removed since the initial scan

        The content of MultiRepo is adjusted accordingly
        '''
        new_repo_names = []
        if self.base_dir == '':
            return [], []
        self.base_path = pathlib.Path(self.base_dir)
        for d in scan_git_dirs(str(self.base_path)):
            repo = pathlib.Path(d).parent
            repo_name = normalize_path(repo.relative_to(self.base_path))
            new_repo_names.append(repo_name)

        added_repo_names = set(new_repo_names) - set(self.repo_names)
        rm_repo_names = set(self.repo_names) - set(new_repo_names)
        added_repo = []
        for repo_name in added_repo_names:
            repo_path = normalize_path((self.base_path / repo_name).resolve())
            repo_info = MgRepoInfo(repo_name, repo_path, repo_name)
            added_repo.append(repo_info)

        rm_repo = [ self.repo_dict[repo_name] for repo_name in rm_repo_names ]
        return added_repo, rm_repo


    def adjust_git_repos(self, added_repos: List['MgRepoInfo'], rm_repo: List['MgRepoInfo']) -> None:
        '''Adjust the internal list of repos according to the repos added and removed.'''
        for repo in rm_repo:
            del self.repo_names[self.repo_names.index(repo.name)]
            del self.repo_dict[repo.name]
            del self.repo_list[ self.repo_list.index(repo) ]

        for repo in added_repos:
            self.repo_dict[repo.name] = repo
            self.repo_list.append(repo)
            self.repo_names.append(repo.name)
            # don't forget that we want to know when the repo is deleted!
            repo.repo_deleted.connect(self.slotRepoDeleted)

        self.repo_names.sort(key=lambda name: name.lower())
        self.repo_list.sort(key=lambda repo: repo.name.lower())
        dbg('New repo list:\n%s' % self.repo_names)


    def exportCsv(self, fname: str, fieldsRequested: Optional[Dict[str, bool]] = None) -> None:
        '''Export the view on the repo to the CSV'''
        with open(fname, 'w', newline='', errors='replace') as csvf:
            writer = csv.writer(csvf, delimiter=';')
            writer.writerow( ['Path', 'HEAD', 'current branch', 'current tag', 'commit sha1', 'url', 'date'] )

            for repo in sorted(self.repo_list, key=lambda repo: repo.relpath):
                QCoreApplication.processEvents()  # give a chance to asynchronous jobs to complete
                # fetching the information but normally, it was fetched in advance
                repo.ensure_head_and_url_and_commit_date(blocking=True)

                repo_url = anonymise_git_url(repo.url or '')

                if fieldsRequested is None:
                    writer.writerow( [repo.name, repo.head, repo.branch, repo.tag, repo.commit_sha1, repo.commit_date, repo_url] )
                else:
                    content = []
                    content.append(repo.name if fieldsRequested['path'] else '')
                    content.append(repo.head if fieldsRequested['head'] else '')
                    content.append(repo.branch if fieldsRequested['branch'] else '')
                    content.append(repo.tag if fieldsRequested['tag'] else '')
                    content.append((repo.commit_sha1 or '') if fieldsRequested['commit_sha1'] else '')
                    content.append((repo_url or '') if fieldsRequested['url'] else '')
                    content.append((repo.commit_date or '') if fieldsRequested['commit_date'] else '')
                    writer.writerow( content )


class DiffState(enum.Enum):
    '''State of the diff versus the reference branch.

    It describes *why* the diff is not available, which is more robust than comparing the
    display message (which is user/translation facing).
    '''
    OK = 0              # ahead/behind are computed
    NO_BRANCH = 1       # detached HEAD, empty repo: there is no branch to compare
    NO_REFERENCE = 2    # there is a branch, but no branch can be used as a reference
    REF_NOT_FOUND = 3   # the reference branch does not exist (anymore)
    NOT_COMPUTED = 4    # computation not done yet


class MgRepoInfo(QObject):
    '''Class managing the access to a repository.

    When the class is created, it does not fetch any information.

    Use:
    - fill_repo_info() to fill the base information about a repository
    - fill_repo_url() to also fill the url part
    - fill_last_commit() to fill the last commit part.
    '''

    # Internal conventions:
    # last_commit: empty when not filled, not empty when filled => always a string

    name: str                   # name of the repo == relative path to the base directory
    relpath: str                # the relative path of this repo to the base dir, usually same as name
    fullpath: str               # the full path to the repository, used for running git commands
    url: Optional[str]          # None when not filled yet, string (possibly empty) when filled
    is_submodule: bool          # True/False, filled during RepoInfo creation
    is_submodule_parent: bool   # True/False, filled during RepoInfo creation
    status: str                 # emtpy string when not filled, string when filled. Description of the modified files
    tag: str                    # current tag we are on, if any. Empty string when not pointing on a tag
    branch: str                 # current branch we are on, if any. Emtpy string when not on a branch, "<empty repo>" is also a valid value
    head: str                   # description of what head points: "branch XXX", "tag XXX", "commit XXX", "<empty repo>"
    last_commit: str            # message of the last commit
    commit_date: Optional[str]  # date of the last commit
    commit_sha1: Optional[str]  # sha1 of the last commit, None if not set
    diff: Optional[str]         # diff of the last commit if any
    diff_summary: Optional[str] # list of modified files in the diff
    remote_branch: str          # remote-branch of any, or empty string
    remote_synchro: str         # informative message about sync with remote branch:
                                    # "xx to push, yy to pull"
                                    # "remote branch gone"
                                    # "NA for local branch"
                                    # "up-to-date"
    branches_local: List[str]   # list of all local branches on this repo
    branches_remote: List[str]  # list of all remote branches on this repo
    branches_filled: bool       # True when the attributes branches_* have been filled
    tags: Optional[str]         # all the tags pointing at this commit. None when not filled, comma separated list of tags
    all_tags: List[str]   # all tags existing on this repo
    all_tags_filled: bool           # set when all tags of the repo
    files_sha1: List[Tuple[str, str]]  # List of (files, sha1)
    files_sha1_filled: bool           # set when files sha1 of the repo is filled
    is_deleted: bool                # set to True when emitting the signal repo_deleted

    # diff information: delta of commits between the reference branch and the current branch
    diff_ref: Optional[str]         # reference branch chosen by the user. None means: auto-detect it
    diff_ref_used: str              # reference branch actually used to compute the diff, once computed
    diff_ahead: Optional[int]       # nb of commits in the current branch not in the reference branch, None if not computed
    diff_behind: Optional[int]      # nb of commits in the reference branch not in the current branch, None if not computed
    diff_error: str                 # non empty when the diff could not be computed (ref not found, ...)
    diff_state: 'DiffState'         # why the diff is available or not (see DiffState)

    tag_or_commit: Optional[str]    # internal field, used in log -1
    force_blocking_git: bool        # internal field, used in ensure_all_filled()
    diff_ref_branch: str            # internal field, branch for which diff_ref was computed, to reset diff_ref on branch change
    diff_ref_resolved: Optional[str] # internal field, reference branch resolved by auto-detection
    diff_ref_upstream: str          # internal field, upstream branch of the current branch, if any
    diff_generation: int            # internal field, incremented on each computation, to discard stale async results


    # signals to emit
    repo_update_in_progress = Signal(str)
    repo_info_available = Signal(str)
    repo_deleted = Signal(str)
    diff_updated = Signal(str)


    def __repr__(self) -> str:
        s = 'MgRepoInfo< %s >' % self.name
        return s


    def __init__(self, name: str, fullpath: str, relpath: str = '') -> None:
        super().__init__()

        # normalize the name between / and \
        self.name = normalize_path(name)
        self.relpath = normalize_path(relpath)
        self.force_blocking_git = False

        self.cb_repo_info_available: Optional[Callable[[str], Any]] = None

        # full path to our repo
        self.fullpath = normalize_path(pathlib.Path(fullpath).resolve())
        self.is_submodule = (pathlib.Path(self.fullpath) / '.git').is_file()
        self.is_submodule_parent = (pathlib.Path(self.fullpath) / '.gitmodules').is_file()

        # the reference branch chosen by the user is kept in memory for the whole life of the
        # MgRepoInfo object: it must survive the refresh() calls. None means: auto-detect it.
        self.diff_ref = None
        self.diff_ref_branch = ''
        self.diff_ref_resolved = None
        self.diff_ref_upstream = ''
        self.diff_generation = 0

        self._clear_all()

    def _clear_all(self, clearUrl: bool = True) -> None:
        dbg(f'clear_all(clearUrl={clearUrl}) - {self.name}')
        self._clear_basic_info()
        if clearUrl:
            self.url = None
        self.last_commit = ''
        self.diff = None
        self.diff_summary = None
        self.commit_sha1 = None
        self.tag_or_commit = None
        self.commit_date = None
        self.branches_filled = False
        self.branches_local = []
        self.branches_remote = []
        self.is_deleted = False
        self._clear_diff()


    def abortBecauseRepoDeleted(self) -> bool:
        '''Called to check if repo has been deleted.
        Emits the appropriate signal and return True if repo was deleted.
        This is to be called each time git returns an error code'''

        # we can use os.path.exists() here even in flatpak because we have requested access to the host
        # home user FS
        if not os.path.exists(self.fullpath)  \
            or not os.path.exists(os.path.join(self.fullpath, '.git')):
            self.is_deleted = True
            self.repo_deleted.emit(self.relpath)
            return True

        return False


    def _clear_basic_info(self) -> None:
        '''Clear the basic information on a repo, displayed in the main window: head, branch, tag, status, remote_branch, tags'''
        dbg('clear_basic_info() - %s' % self.name)
        self.branch = ''
        self.tag = ''
        self.head = ''
        self.remote_branch = ''
        self.status = ''
        self.remote_synchro = ''
        self.tags = None
        self.all_tags = []
        self.all_tags_filled = False
        self.files_sha1 = []
        self.files_sha1_filled = False
        self._clear_diff()


    def _clear_diff(self) -> None:
        '''Clear the diff vs reference branch information.

        The reference branch chosen by the user is kept: it is only cleared by set_diff_ref().
        '''
        dbg('clear_diff() - %s' % self.name)
        self.diff_ref_used = ''
        self.diff_ahead = None
        self.diff_behind = None
        self.diff_error = ''
        self.diff_state = DiffState.NOT_COMPUTED


    def deepRefresh(self) -> 'MgRepoInfo':
        '''Reread all relevant information from git repositories, erasing remote url '''
        dbg('deepRefresh() - %s' % self.name)
        return self._refresh(True)


    def hasModifiedFiles(self) -> bool:
        '''Return:
        - True if status is ready and some files are locally modified
        - False if status is not ready or if no files are modifed
        '''
        return self.status != 'OK'


    def refresh(self) -> 'MgRepoInfo':
        '''Reread all relevant information from git repositories, keeping remote url'''
        dbg('refresh() - %s' % self.name)
        return self._refresh(False)


    def _refresh(self, clearUrl: bool) -> 'MgRepoInfo':
        '''Reread all relevant information from git repositories, and keep or clear url depending on parameter'''
        dbg(f'_refresh(clearUrl={clearUrl}) - %s' % self.name)
        self._clear_all(clearUrl)
        self.fill_repo_info()
        return self


    def nice_status(self) -> str:
        '''Nicer status line, longer to display'''
        s = self.status
        return s


    def head_info(self) -> Tuple[str, str]:
        '''Return head information depending on where head points:
        Examples:
            ('branch', 'dev')
            ('tag', 'v1.1')
            ('commit', '1234566FF')
            ('', '')     # empty repo
        '''
        if self.head and self.head.find('<empty repo>') == -1:
            # branch or tag or commit
            head_type, head = self.head.split(' ')
        else:
            head_type, head = '', ''
        return head_type, head


    def repo_info_is_available(self) -> None:
        '''Called when basic information has been filled (result of calling fill_repo_info()).

        Actions:
        * calls the callback self.cb_repo_info_available if set, and reset it to None
        * emit the signal repo_info_available
        '''
        if self.cb_repo_info_available is not None:
            # set self.cb_repo_info_available to None first, to avoid recursive calls
            cb_repo_info_available = self.cb_repo_info_available
            self.cb_repo_info_available = None
            cb_repo_info_available(self.name)

        self.repo_info_available.emit(self.name)


    def ensure_all_filled(self) -> 'MgRepoInfo':
        '''Ensure that all information of the repo, including URL is filled.

        To be called when displaying properties for example
        '''
        dbg('ensure_all_filled() - %s' % self.name)

        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = True

            if self.status == '':
                # not filled yet
                self.fill_repo_info()

            self.ensure_url()
            self.ensure_last_commit()
            self.ensure_tags()
            self.ensure_diff_summary()
            self.ensure_diff()
            self.ensure_commit_date()
        finally:
            self.force_blocking_git = old_force_blocking_git
        return self


    def ensure_head_and_url_and_commit_date(self, blocking: bool = False) -> None:
        '''Ensure that the fields 'head' and 'url' and 'commit_date' are filled.
        If blocking is True, the call is blocking. Else, an asynchronous call is made'''
        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking

            if self.head == '':
                self.fill_repo_info()
            self.ensure_url()
            self.ensure_commit_date()
        finally:
            self.force_blocking_git = old_force_blocking_git


    def ensure_head_and_url(self, blocking: bool = False, cb_info_and_url_avail: Optional[Callable[[str], Any]] = None) -> None:
        '''Ensure that the fields 'head' and 'url' are filled.
        If blocking is True, the call is blocking. Else, an asynchronous call is made'''
        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking

            def local_cb_url(_url: str) -> None:
                if cb_info_and_url_avail is not None:
                    cb_info_and_url_avail(self.name)

            def local_cb_fill_repo_info(_repo_name: str) -> None:
                # called when repository information is available
                self.ensure_url(local_cb_url)

            # basic information is missing
            if self.head == '':
                self.fill_repo_info(local_cb_fill_repo_info)
                return

            self.ensure_url(local_cb_url)

        finally:
            self.force_blocking_git = old_force_blocking_git


    def ensure_url(self, cb_url: Optional[Callable[[str], Any]] = None) -> None:
        '''Ensure that url field is correctly filled. If provided callback is called synchronously or asynchronously
        with the URL'''
        if self.url is not None:
            if cb_url:
                cb_url(self.url)
            return

        self.fill_repo_url(cb_url)


    def ensure_last_commit(self, cb_last_commit: Optional[Callable[[str, str], Any]] = None) -> None:
        '''Ensure that the last_commit field gets filled

        Calls cb_last_commit() when the last_commit information is available. This
        is either immediate or pending the git command execution.

        The call to cb_last_commit is done with: cb_last_commit(<repo_name>, <last_commit_content>)
        '''
        dbg('ensure_last_commit() - %s' % self.name)
        if self.last_commit:
            if cb_last_commit:
                cb_last_commit(self.name, self.last_commit)
            return

        self.fill_last_commit(cb_last_commit)


    def fill_last_commit(self, cb_last_commit: Optional[Callable[[str, str], Any]] = None) -> None:
        '''Force the filling of the fields:
         - last_commit
         - commit_date (side-effect)
         - commit_sha1 (side-effect)
         '''

        # local function to allow calling the callback
        def local_fill_last_commit_git_log_done(repo_name: str, git_exit_code: int, git_output: str) -> None:
            self.cb_fill_repo_info_log_done(repo_name, git_exit_code, git_output)
            if cb_last_commit:
                cb_last_commit(repo_name, self.last_commit)

        # errors possible for empty repository
        self.git_exec_async_here(['log', '-1'], local_fill_last_commit_git_log_done, allow_errors=True)


    def ensure_diff(self, cb_fill_diff: Optional[Callable[[str, str], Any]] = None) -> None:
        '''Ensure that diff information is filled'''
        dbg('ensure_diff() - %s' % self.name)
        if self.diff is not None:
            if cb_fill_diff:
                cb_fill_diff(self.name, self.diff)
            return

        def local_cb_fill_diff_done(repo_name: str, exit_code: int, diff_out: str) -> None:
            if exit_code != 0:
                self.abortBecauseRepoDeleted()
                return
            self.diff = diff_out
            if cb_fill_diff:
                cb_fill_diff(repo_name, self.diff)

        # errors possible when repo is deleted
        self.git_exec_async_here(['diff', '-u', '--patience', '--stat'], local_cb_fill_diff_done, allow_errors=True)


    def ensure_diff_summary(self, cb_fill_diff_summary: Optional[Callable[[str, str], Any]] = None, blocking: bool = False) -> None:
        '''Ensure that diff summary is filled'''
        dbg('ensure_diff_summary() - %s' % self.name)
        if self.diff_summary is not None:
            if cb_fill_diff_summary:
                cb_fill_diff_summary(self.name, self.diff_summary)
            return

        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking

            def local_cb_git_diff_stat_done(repo_name: str, exit_code: int, diff_out: str) -> None:
                if exit_code != 0:
                    self.abortBecauseRepoDeleted()
                    return

                self.diff_summary = diff_out
                if cb_fill_diff_summary:
                    cb_fill_diff_summary(repo_name, self.diff_summary)

            # errors possible when repo is deleted
            self.git_exec_async_here(['diff', '--stat'], local_cb_git_diff_stat_done, allow_errors=True)
        finally:
            self.force_blocking_git = old_force_blocking_git


    def ensure_commit_date(self) -> None:
        '''Ensure that field commit_date is filled'''
        if self.commit_date is None:
            self.fill_last_commit()   # fill fill self.last_date as a side-effect


    def ensure_tags(self) -> None:
        '''Ensure that fields are filled: tags'''
        dbg('ensure_tags() - %s' % self.name)
        if self.tags is None:
            self.fill_tags()

    def ensure_sha1(self, cb_commit_sha1: Optional[Callable[[str], Any]] = None, blocking: bool = False) -> None:
        '''Ensure that the sha1 information is available. If blocking is True,
        the function will return only after the sha1 is available.'''

        if self.commit_sha1 is not None:
            # we already have it
            if cb_commit_sha1:
                cb_commit_sha1(self.commit_sha1)
            return

        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking

            local_cb_last_commit: Optional[Callable[[str, str], None]]
            if cb_commit_sha1:
                def local_cb_last_commit(_repoName: str, _lastCommit: str) -> None:
                    cb_commit_sha1(self.commit_sha1 or '')
            else:
                local_cb_last_commit = None

            # request sha1 with log -1
            self.fill_last_commit(local_cb_last_commit)

        finally:
            self.force_blocking_git = old_force_blocking_git


    def fill_tags(self) -> None:
        '''Fill the following fields: tags (blocking)'''
        dbg('fill_tags() - %s' % self.name)
        if self.last_commit == MSG_NO_COMMIT:
            # no commits means no tags...
            self.tags = ''
            return
        self.tags = ' '.join(self.git_exec_blocking_here('tag', '--points-at', 'HEAD').strip().split('\n'))


    def fill_repo_url(self, cb_url: Optional[Callable[[str], Any]] = None) -> None:
        '''Fill the URL part of the repo: field url and calls the callback if any when done'''
        dbg('fill_repo_url() - %s' % self.name)

        if cb_url:
            def local_cb_fill_git_remote_done(repo_name: str, git_exit_code: int, remote_out: str) -> None:
                self.cb_fill_git_remote_done(repo_name, git_exit_code, remote_out)
                cb_url(self.url or '')
        else:
            local_cb_fill_git_remote_done = self.cb_fill_git_remote_done

        # errors possible when repo is deleted
        self.git_exec_async_here(['remote', '--verbose'], local_cb_fill_git_remote_done, allow_errors=True)


    def cb_fill_git_remote_done(self, repo_name: str, git_exit_code: int, remote_out: str) -> None:
        self.url = ''
        '''Output looks like:       
        origin  https://toto@titi.org/toto/multigit.git (fetch)
        origin  https://toto@titi.org/toto/multigit.git (push)

        or nothing if no remote has been set
        or more lines if there are multiple remotes
        '''
        if git_exit_code != 0:
            self.abortBecauseRepoDeleted()
            return

        # We give priority to origin and (fetch)
        remote_out_lines = [ l.split(maxsplit=1) for l in remote_out.split('\n') if len(l) ]
        if len(remote_out_lines) == 0:
            return
        origin_url = [ url for (name, url) in remote_out_lines if 'origin' == name]
        if len(origin_url) == 0:
            # no origin, uncommon!
            # but there are other lines to interpret, try them
            origin_url = [url for (name, url) in remote_out_lines]
        url_method = [ l.rsplit(' ', maxsplit=1) for l in origin_url ]
        fetch_url = [ url for url,method in url_method if method == '(fetch)' ]
        assert len(fetch_url) > 0
        self.url = fetch_url[0]


    def fill_repo_info(self, cb_repo_info_available: Optional[Callable[[str], Any]] = None) -> None:
        '''Fill the following fields:
        - status
        - head
        - branch
        - tag
        - remote_synchro

        May also fill:
        - diff
        - last_commit
        - commit_date
        - commit_sha1
        - tags

        The diff versus the reference branch is computed at the end, once the repo information
        is available (see fill_diff_info()).
        '''
        dbg('fill_repo_info() - %s' % self.name)
        self._clear_basic_info()
        self.cb_repo_info_available = cb_repo_info_available
        self.repo_update_in_progress.emit(self.name)
        # errors possible when repo is deleted
        self.git_exec_async_here(['status', '--porcelain', '--branch'], self.cb_fill_repo_info_status_done,
                                 allow_errors=True)


    re_status_mod_files = re.compile('([MDRCUA ][MDRCUA]|[MDRCUA][MDRCUA ]) (.+)')
    re_status_conflict_files = re.compile('(AA|DD|U.|.U) (.+)')


    def cb_fill_repo_info_status_done(self, _repo_name: str, git_exit_code: int, status_out: str) -> None:
        '''Called after git status'''
        dbg(f'fill_repo_info_status_done() - {self.name}, exit_code={git_exit_code}')
        if git_exit_code != 0:
            self.abortBecauseRepoDeleted()
            return

        '''git status output:
        "## No commits yet on master
            -> no commit yet
        "## Initial commit on master" 
            -> ???
        "## <branch name>" 
            -> on a branch, no remote
        "## <branch name>...<remote branch name>" 
            -> on a branch, with remote, up-to-date
        "## <branch name>...<remote branch name> [behind N]" 
            -> on a branch, with remote, not uptodate
        "## <branch name>...<remote branch name> [ahead N]" 
            -> on a branch, with remote, not uptodate
        "## HEAD (no branch)" 
            -> detached head

        "?? filename"
            -> untracked files

        " M <fname with or without quotes>"
        " D <fname>"
        " R <fname>"
        " C <fname>"
        " U <fname>"
            -> modified file name
        " A <fname> -> <fname>"
            -> renamed file name
        '''
        status_out_lines = status_out.split('\n')
        conflict_files = [ self.re_status_conflict_files.match(l).group(2)  # type: ignore # mypy does not understand theat the None value is excluded from the list
                      for l in status_out_lines
                      if self.re_status_conflict_files.match(l)
                      ]
        mod_files = [ self.re_status_mod_files.match(l).group(2)  # type: ignore # mypy does not understand theat the None value is excluded from the list
                        for l in status_out_lines 
                        if self.re_status_mod_files.match(l)
        ]
        
        # mod_files also captures conflict files, so trim them out
        mod_files = [ f for f in mod_files if f not in conflict_files ]


        if len(mod_files)  + len(conflict_files) == 0:
            # nothing modifed, no conflicts
            self.status = 'OK'
            self.diff = ''
        else:
            self.status = ''
            if len(mod_files) > 0 and len(conflict_files) > 0:
                self.status = f'{len(conflict_files)} conflicted, {len(mod_files)} modified'
            elif len(mod_files) > 0:
                self.status = f'{len(mod_files)} modified'
            elif len(conflict_files) > 0:
                self.status = f'{len(conflict_files)} conflicted'

        if '## HEAD (no branch)' in status_out:
            # HEAD is detached
            self.git_exec_async_here(['branch'], self.cb_fill_repo_info_branch_done)
            return

        # HEAD is not detached, we are on a branch or on an empty repo

        if '## No commits yet on' in status_out or \
            '## Initial commit on' in status_out:
            # repo is only initialized, no commit, no branch yet:
            #   output: "## No commits yet on master"
            # or repo is cloned from an empty repo:
            #   output: "## No commits yet on master...origin/master [gone]"
            self.branch = MSG_EMPTY_REPO
            self.head = MSG_EMPTY_REPO
            self.tags = ''
            self.commit_sha1 = ''
            self.commit_date = ''
            self.last_commit = MSG_NO_COMMIT
            self.remote_synchro = ''
            self.repo_info_is_available()
            self.safe_fill_diff_info()
            return

        # HEAD is not detached, we are on a branch, we can fetch its name from status
        # we can also fetch the remote name, and the status vs remote branch (ahead, behind)
        status_out_header = [l for l in status_out_lines if l.startswith('##') ][0]
        if '...' in status_out_header:
            # branch + remote-tracking branch
            self.branch, remote_branch_and_remote_status = status_out_header[3:].split('...')
            self.head = 'branch %s' % self.branch

            if '[' not in remote_branch_and_remote_status:
                self.remote_branch = remote_branch_and_remote_status
                self.remote_synchro = MSG_REMOTE_SYNCHRO_OK
            else:
                # ahead / behind info is present
                self.remote_branch, remote_status = remote_branch_and_remote_status.split(' [')
                remote_status = remote_status.strip(']')
                # remote_status is either: "gone, ahead 33", "behind 2", "ahead 2, behind 3"
                if remote_status == 'gone':
                    # possible cases:
                    # - cloning an empty repo
                    #     output: '## No commits yet on master...origin/master [gone]
                    #     => this is already handled at the beginninig of this function, when looking for
                    #        the string "No commits yet on master". So no need to handle it here
                    # - cloning from a branch, then the remote branch is deleted
                    #     output:  ## master...origin/master [gone]

                    # happens when the tracking branch is gone, or when cloning an empty repo
                    # and then comitting to it
                    self.remote_synchro = MSG_REMOTE_BRANCH_GONE
                else:
                    nb_ahead, nb_behind = match_ahead_behind(remote_status)
                    if nb_ahead > 0 and nb_behind > 0:
                        self.remote_synchro = MSG_REMOTE_TOPUSH_TOPULL % (nb_ahead, nb_behind)
                    elif nb_ahead > 0:
                        self.remote_synchro = MSG_REMOTE_TOPUSH % nb_ahead
                    elif nb_behind > 0:
                        self.remote_synchro = MSG_REMOTE_TOPULL % nb_behind
                    else:
                        assert False, "neither ahead nor behind are positive: ahead = %d, behind = %d" % (nb_ahead, nb_behind)

        else:
            self.branch = status_out_header[3:]
            self.head = 'branch %s' % self.branch
            self.remote_synchro = MSG_LOCAL_BRANCH

        self.repo_info_is_available()
        self.safe_fill_diff_info()
        return


    def cb_fill_repo_info_branch_done(self, _repo_name: str, git_exit_code: int, branch_out: str) -> None:
        '''Called after "git branch" to fetch the status of the local and remote branch more precisely'''
        dbg('fill_repo_info_branch_done() - %s' % self.name)
        if git_exit_code != 0:
            # error already notified to user by previous callback
            self.abortBecauseRepoDeleted()
            return

        '''git branch output:
        * (no branch)        
            -> no information provided on where the head is detached
        * (HEAD detached at XXX)
            -> tag-name or commit sha, as used directly by checkout
        * (HEAD detached from XXX)
            -> detached head, then some commits occured
        * master
            -> on branch master
          other_branch
            -> other branch also exists
        '''
        branch_out_lines = branch_out.split('\n')

        # if we need to call "git log -1", we need a local function callback to emit the signal repo_info_available
        def local_fill_repo_info_log_done(repo_name: str, git_exit_code: int, git_log_out: str) -> None:
            self.cb_fill_repo_info_log_done(repo_name, git_exit_code, git_log_out)
            self.repo_info_is_available()

        # note: the parenthesized content of the line is localized by git (e.g. "(HEAD scollegato su tag1)"
        # in italian), so we must only rely on the beginning of the line which is not localized
        if '* (HEAD detached at' in branch_out or any(l.startswith('* (HEAD') for l in branch_out_lines):
            # branch output: * (HEAD detached at XXX) => tag-name or commit, used directly by checkout
            # (the text "HEAD detached at" is localized, so we only check the beginning of the line)
            tag_line = [l for l in branch_out_lines if l.startswith('* (HEAD')]
            # remove the '* (HEAD detached at ' prefix to keep only the tag or commit name
            # (we can not rely on the localized content of the message here)
            self.tag_or_commit = tag_line[0].split('(')[-1].rstrip(')').split(' ')[-1].strip()
            if is_not_sha1(self.tag_or_commit):
                # this is a tag
                self.tag = self.tag_or_commit
                self.head = 'tag %s' % self.tag
            else:
                # we can not tell if we are on a commit SHA1 or a tag
                # check using the commit sha1
                self.git_exec_async_here(['log', '-1'], local_fill_repo_info_log_done, allow_errors=True)
                return

            self.repo_info_is_available()
            # detached head on a tag: no branch, the diff column must still be filled (with 'n/a')
            self.safe_fill_diff_info()
            return

        if '* (HEAD detached from' in branch_out or any(l.startswith('* (') for l in branch_out_lines):
            # branch output: * (HEAD detached from XXX) => checkout + commit has occured
            # branch output: * (no branch) => no information provided on where we are detached
            # note: the parenthesized content is localized by git: '(nessun branch)' in italian for
            # '(no branch)', so we only check that the line starts with '* ('
            # use git-log to fetch the commit
            self.git_exec_async_here(['log', '-1'], local_fill_repo_info_log_done, allow_errors=True)
            return

        # we know there is one branch there
        br_line = [l for l in branch_out.split('\n') if '*' in l]
        self.branch = br_line[0][2:]
        self.head = 'branch %s' % self.branch
        self.repo_info_is_available()
        self.safe_fill_diff_info()
        return


    def cb_fill_repo_info_log_done(self, _repo_name: str, git_exit_code: int, git_log_out: str) -> None:
        '''Called after "git log -1" to parse the result'''
        dbg('fill_repo_info_log_done() - %s' % self.name)
        # git returns an error on empty repo, don't bother. Else log -1 should always work
        if git_exit_code != 0:
            if 'does not have any commits yet' in git_log_out:
                self.last_commit = MSG_NO_COMMIT
                self.commit_date = ''
                self.commit_sha1 = ''

            if self.abortBecauseRepoDeleted():
                return

        self.last_commit = git_log_out
        log_out_lines = git_log_out.split('\n')

        for l in log_out_lines:
            if l.startswith('Date:'):
                self.commit_date = l[6:].strip()
                break
        else:
            warn('Could not locate the Date line inside the log -1 response')

        self.commit_sha1 = log_out_lines[0].split(' ')[1].strip()
        if self.tag_or_commit:
            # we had the message "detached at XXX" and we try to figure out
            # if XXX is a commit or a tag
            if self.tag_or_commit in self.commit_sha1:
                # this was a commit
                self.head = 'commit %s' % self.tag_or_commit[:SHORT_SHA1_NB_DIGITS]
            else:
                # this was a tag
                self.head = 'tag %s' % self.tag_or_commit
                self.tag = self.tag_or_commit
            self.tag_or_commit = None

        elif self.head == '':
            # head is not set yet, we were on a detached head with no information
            self.head = 'commit %s' % self.commit_sha1[:SHORT_SHA1_NB_DIGITS]
        else:
            # we are just parsing the output of log -1, nothing special to do here
            pass

        # 'git log -1' is the last step of the detached head / tag / commit cases: the diff can not
        # be computed on a branch here, but the column must be filled (with the 'n/a' message)
        self.safe_fill_diff_info()


    ##########################################################################
    #
    #       Diff vs reference branch
    #
    ##########################################################################

    # candidate reference branches used when the user did not choose one explicitly (auto mode).
    # The candidates are tried in this order and exempt the current branch.
    DIFF_REF_AUTO_CANDIDATES = ['main', 'master', 'develop', 'dev', 'trunk', 'stage', 'staging',
                                'test', 'testing', 'next', 'release']


    def set_diff_ref(self, diff_ref: Optional[str]) -> None:
        '''Set the reference branch used for the diff column. None means auto-detection.

        The value is kept in memory only: calling refresh() on the repo recomputes the diff with it.
        '''
        dbg(f'set_diff_ref({diff_ref}) - {self.name}')
        self.diff_ref = diff_ref or None
        self.diff_ref_resolved = None
        self.diff_ref_upstream = ''
        self.diff_ref_branch = self.branch
        self._clear_diff()


    def diff_ref_auto_detected(self) -> bool:
        '''Return True when the reference branch is auto-detected (not chosen by the user)'''
        return self.diff_ref is None


    def diff_summary_text(self) -> str:
        '''Return the text displayed in the diff column'''
        if self.diff_error:
            # keep the reference branch name visible: it tells which branch failed to resolve
            if self.diff_ref_used:
                return '%s: %s' % (self.diff_ref_used, self.diff_error)
            return self.diff_error
        if self.diff_ahead is None or self.diff_behind is None:
            return ''
        if self.diff_ahead == 0 and self.diff_behind == 0:
            text = MSG_DIFF_UP_TO_DATE
        elif self.diff_behind == 0:
            text = MSG_DIFF_AHEAD % self.diff_ahead
        elif self.diff_ahead == 0:
            text = MSG_DIFF_BEHIND % self.diff_behind
        else:
            text = MSG_DIFF_AHEAD_BEHIND % (self.diff_ahead, self.diff_behind)
        if self.diff_ref_used:
            return '%s: %s' % (self.diff_ref_used, text)
        return text


    def safe_fill_diff_info(self) -> None:
        '''Compute the diff versus the reference branch, without letting an error break the repo information.

        The diff is only an informative column: a failure here must never prevent the rest of the
        repository information from being displayed.
        '''
        try:
            self.fill_diff_info()
        except Exception:
            dbg('Could not compute the diff versus the reference branch for %s:\n%s'
                % (self.name, traceback.format_exc()))
            self.diff_ahead = None
            self.diff_behind = None
            self.diff_state = DiffState.REF_NOT_FOUND
            self.diff_error = MSG_DIFF_REF_NOT_FOUND
            self.diff_updated.emit(self.name)


    def fill_diff_info(self, cb_diff_done: Optional[Callable[[str], Any]] = None) -> None:
        '''Compute the delta of commits between the reference branch and the current branch.

        The reference branch is resolved here (via ensure_diff_ref_resolved), so that the
        auto-detection is performed once per refresh, when the information about head and remote
        branch is available. This is the only entry point of the computation: the properties dialog
        goes through ensure_diff_info_blocking(), which wraps this call in blocking mode.

        The callback, if any, is called with the repo name once the diff is computed.
        '''
        dbg('fill_diff_info() - %s' % self.name)
        self._clear_diff()

        def local_cb_diff_done() -> None:
            self.diff_updated.emit(self.name)
            if cb_diff_done:
                cb_diff_done(self.name)

        # if the branch has changed since the last computation, come back to auto-detection:
        # both an explicitly chosen reference and the auto-detected one are tied to the previous branch.
        # Note: an empty previous branch means 'not computed yet' (first refresh), not a branch change:
        # the choice made by the user before the first refresh must not be discarded.
        if self.diff_ref_branch and self.diff_ref_branch != self.branch:
            dbg('fill_diff_info() - branch changed from %s to %s, resetting the diff reference branch'
                % (self.diff_ref_branch, self.branch))
            self.diff_ref = None
            self.diff_ref_resolved = None
        self.diff_ref_upstream = ''
        self.diff_ref_branch = self.branch

        if not self.branch or self.branch == MSG_EMPTY_REPO:
            # no branch, no diff possible
            self.diff_state = DiffState.NO_BRANCH
            self.diff_error = MSG_DIFF_NO_BRANCH
            local_cb_diff_done()
            return

        self.ensure_diff_ref_resolved(lambda _repo_name: self._fill_diff_counts(local_cb_diff_done))


    def ensure_diff_info_blocking(self) -> None:
        '''Compute the diff synchronously, for the callers that display it immediately (properties dialog).

        Without this, fill_diff_info() schedules an asynchronous git command and the caller reads
        an empty result.
        '''
        old_force_blocking_git = self.force_blocking_git
        try:
            # note: this makes the rev-list call blocking (see git_exec_async_here)
            self.force_blocking_git = True
            self.fill_diff_info()
        finally:
            self.force_blocking_git = old_force_blocking_git


    def ensure_diff_ref_resolved(self, cb_resolved: Callable[[str], Any]) -> None:
        '''Ensure that diff_ref_resolved is filled, then call cb_resolved().'''
        if self.diff_ref:
            # the user has chosen the reference branch, nothing to resolve
            self.diff_ref_used = self.diff_ref
            cb_resolved(self.name)
            return

        if self.diff_ref_resolved is not None:
            self.diff_ref_used = self.diff_ref_resolved
            cb_resolved(self.name)
            return

        # auto-detection step 1: the upstream branch of the current branch
        # (errors are allowed: a branch without upstream is a normal situation)
        upstr = self.git_exec_blocking_here('rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}',
                                           allow_errors=True).strip()
        if self._is_valid_diff_ref_name(upstr):
            # keep the upstream for later: it is only a good reference when the branch is not just
            # tracking itself on origin (see below), so the local branch detection must run first
            self.diff_ref_upstream = upstr

        # auto-detection step 2: a local branch (the branch we forked from)
        self.diff_ref_resolved = self._guess_diff_ref_from_branches()

        if not self.diff_ref_resolved and self.diff_ref_upstream:
            # nothing better locally: the upstream branch is the reference, even when it is the same
            # branch on origin (this is the normal case for a plain clone)
            self.diff_ref_resolved = self.diff_ref_upstream

        if self.diff_ref_resolved:
            self.diff_ref_used = self.diff_ref_resolved
        cb_resolved(self.name)


    def _guess_diff_ref_from_branches(self) -> Optional[str]:
        '''Return the reference branch to use in auto mode.

        The detection is done in this order:
        1. the branch from which the current branch was created (reflog of the current branch)
        2. the branch pointed by origin HEAD (the default branch of the remote)
        3. the well-known branch names (main, master, develop, dev, ...)
        4. the remote branch sharing the longest path prefix with the current branch
        5. the branch sharing the most commits with the current branch

        Auto-detection never returns the current branch as its own reference (the user can still
        pin it explicitly with the right click menu, in which case the diff is trivially up-to-date).

        Note: we deliberately do not use self.ensure_branches_filled(), because filling the
        list of branches is a more heavy operation which shall stay under the control of the UI.
        '''
        current_branch = self.branch if self.branch != MSG_EMPTY_REPO else ''

        # the list of branches known by the repo may only contain the current branch (the branch
        # list is filled lazily by the UI), so we get the real list from git in that case
        known_branches = list(self.branches_local) + list(self.branches_remote)
        existing_branches = self._existing_branches_quick() if len(known_branches) <= 1 else known_branches
        if current_branch and current_branch not in existing_branches:
            # we need the current branch in the list to be able to detect a single branch repository
            existing_branches = existing_branches + [current_branch]

        # step 1: the branch this branch was created from. This is the most reliable information:
        # it is the true parent of the current branch, even when a 'main' branch also exists.
        candidate = self._guess_diff_ref_from_reflog(current_branch, existing_branches)
        if candidate:
            return candidate

        if existing_branches == [current_branch]:
            # single branch repository: there is no other branch to compare with
            return None

        # step 2: the default branch of the remote
        # (we can not use `rev-parse origin/HEAD`: it does not give the pointed branch when
        # origin/HEAD is not a symbolic ref, and some remotes never provide it)
        origin_head_ref = self.git_exec_blocking_here('symbolic-ref', '--short', 'refs/remotes/origin/HEAD',
                                                     allow_errors=True).strip()
        if self._is_valid_diff_ref_name(origin_head_ref):
            origin_candidate = self._clean_diff_ref_name(origin_head_ref)
            # the remote default branch may be the current branch itself: it is then useless as a reference
            if origin_candidate != current_branch:
                return origin_candidate

        # step 3: the well-known branch names.
        # Note: 'main' and 'master' come first in the candidates list, but a branch created from HEAD
        # may have been forked from another mainline branch (dev, develop, ...). In that case, the
        # mainline branches are preferred over main/master, which are then only used as a fallback.
        mainline_candidates = [c for c in MgRepoInfo.DIFF_REF_AUTO_CANDIDATES if c not in ('main', 'master')]
        for name_candidate in mainline_candidates:
            if name_candidate in existing_branches and name_candidate != current_branch:
                return self._clean_diff_ref_name(name_candidate)
        for name_candidate in ('main', 'master'):
            if name_candidate in existing_branches and name_candidate != current_branch:
                return self._clean_diff_ref_name(name_candidate)

        # step 4: the remote branch sharing the longest path prefix with the current branch
        guessed = self._guess_diff_ref_from_prefix(current_branch, existing_branches)
        if guessed:
            return guessed

        # step 5: the branch which is the most contained in the current branch (typically the branch
        # the current branch was forked from), then the oldest one as a last resort
        return self._guess_diff_ref_from_containment(current_branch, existing_branches)


    def _guess_diff_ref_from_containment(self, current_branch: str, existing_branches: List[str]) -> Optional[str]:
        '''Return the branch sharing the most commits with the current branch.

        For 'main' and 'base2' based on the same commit, 'base2' is chosen as the reference
        because it has no commit that 'main' does not have (the current branch is ahead only).
        '''
        best_candidate = None
        best_score: Optional[Tuple[int, int]] = None
        for branch in existing_branches:
            branch = self._clean_diff_ref_name(branch)
            if branch == current_branch:
                continue
            counts = self.git_exec_blocking_here('rev-list', '--count', '--left-right',
                                                 '%s...HEAD' % branch, '--', allow_errors=True).split()
            if len(counts) != 2:
                continue
            try:
                # counts[0] = commits in the reference branch and not in HEAD
                # counts[1] = commits in HEAD and not in the reference branch
                nb_behind, nb_ahead = int(counts[0]), int(counts[1])
            except ValueError:
                continue
            if nb_behind > 0:
                # the candidate has commits that the current branch does not have: it is not an
                # ancestor of the current branch, so it can not be the branch we are based on
                # (typical case: a sibling branch, created from the same commit as the current one)
                continue
            score = (nb_behind, nb_ahead)
            if best_score is None or score < best_score:
                best_score = score
                best_candidate = branch
        return best_candidate


    def _guess_diff_ref_from_reflog(self, current_branch: str, existing_branches: List[str]) -> Optional[str]:
        '''Return the local branch this branch was created from, according to the branch reflog.'''
        # note: the reflog messages are localized by git, but the "branch: Created from" prefix is not
        candidate: Optional[str]
        reflog_out = self.git_exec_blocking_here('reflog', 'show', '--format=%gs', 'refs/heads/%s' % current_branch,
                                                 allow_errors=True)
        # the reflog is listed most recent first, and the creation entry is the LAST one, but other
        # entries may look like it: scan all the entries instead of stopping at the first one
        for line in reflog_out.split('\n'):
            line = line.strip()
            if not line.startswith('branch: Created from'):
                continue
            created_from = line[len('branch: Created from'):].strip()
            if not created_from or created_from == current_branch:
                continue
            if created_from == 'HEAD':
                # created from the then-current branch: no name given, keep scanning older entries
                continue
            # git gives the name as typed by the user: it can be a local branch, a remote branch
            # ("origin/main"), a commit sha1 or a tag. Only keep the names of known branches.
            candidate = self._clean_diff_ref_name(created_from)
            if candidate in existing_branches and candidate != current_branch:
                return candidate
            # "Created from HEAD" or unknown name: this entry gives no usable information, keep
            # scanning the older entries
            continue
        return None


    def _guess_diff_ref_from_prefix(self, current_branch: str, existing_branches: List[str]) -> Optional[str]:
        '''Return the branch sharing the longest path prefix with the current branch.

        Example: for "feature/1234-login" with branches "develop" and "feature/login",
        "feature/login" is chosen because it shares the "feature" prefix.
        '''
        best_candidate = None
        best_score = 0
        current_parts = current_branch.split('/')[:-1]
        if not current_parts:
            # current branch is a top level branch, no prefix to share
            return None

        for branch in existing_branches:
            branch = self._clean_diff_ref_name(branch)
            if branch == current_branch:
                continue
            branch_parts = branch.split('/')[:-1] if '/' in branch else []
            score = 0
            for part_current, part_branch in zip(current_parts, branch_parts):
                if part_current != part_branch:
                    break
                score += 1
            if score > best_score:
                best_score = score
                best_candidate = branch
        return best_candidate


    def get_base_branch_for_fetch(self) -> Optional[str]:
        '''Return the local base branch of the repository, or None if it can not be determined.

        The base branch is the reference branch used by the Diff column: the branch chosen by the user
        if any, otherwise the auto-detected one. Remote-tracking names ('origin/dev') are reduced to
        their local counterpart ('dev'), because the base branch is a branch of the local repository.
        Empty string and pseudo names (MSG_EMPTY_REPO) are treated as 'no base branch'.
        '''
        try:
            self.ensure_diff_ref_resolved(lambda _repo_name: None)
        except Exception:
            dbg('get_base_branch_for_fetch() - could not resolve the reference branch of %s:\n%s'
                % (self.name, traceback.format_exc()))
            return None
        return self._base_branch_from_ref(self.diff_ref_used)


    def _base_branch_from_ref(self, ref: str) -> Optional[str]:
        '''Convert a reference branch name into the local branch name to update, or None if unusable.'''
        ref = (ref or '').strip()
        if not ref or ref in (MSG_EMPTY_REPO, MSG_DIFF_NO_BRANCH, MSG_DIFF_NO_REF):
            return None
        # a remote-tracking reference names a branch that also exists locally under the same name
        ref = self._clean_diff_ref_name(ref)
        # 'HEAD' and commit hashes are not branches: there is nothing to update locally
        if not self._is_valid_diff_ref_name(ref):
            return None
        if not self._branch_exists_locally(ref):
            return None
        return ref


    def _branch_exists_locally(self, branch: str) -> bool:
        '''Return True when the local branch exists, without relying on the lazily filled branch lists'''
        existing_branches = self._existing_branches_quick()
        if branch in existing_branches:
            return True
        # the quick listing also returns remote branches as bare names, so a name match is not enough:
        # make sure the branch really exists under refs/heads/
        return bool(self.git_exec_blocking_here('rev-parse', '--verify', '--quiet', 'refs/heads/%s' % branch,
                                                allow_errors=True).strip())


    def get_fetch_update_ref_commands(self) -> Optional[List[List[str]]]:
        '''Return the git command sequence updating the base branch from the remote, or None if not possible.

        The base branch (see get_base_branch_for_fetch()) is refreshed from origin with:
            git fetch origin <branch>:<branch>
        which updates the local branch without checking it out. git refuses this operation when the
        branch is the one currently checked out ("refusing to fetch into branch ... checked out"),
        which is the most common case: the base branch is often the branch we are working on. In that
        situation the equivalent and safe operation is a fast-forward update of the fetched branch.
        '''
        base_branch = self.get_base_branch_for_fetch()
        if not base_branch:
            return None

        if base_branch == self.branch:
            # git refuses to fetch into the current branch, and updating it in place would move HEAD
            # under the user's feet: only a fast-forward is allowed, never a merge or a rebase
            return [
                ['fetch', 'origin', base_branch],
                ['merge', '--ff-only', 'origin/%s' % base_branch],
            ]

        # explicit refs/heads/ destination: without it git would also create a remote-tracking ref
        # for the source, and the qualified form is unambiguous about what is written
        return [['fetch', 'origin', '%s:refs/heads/%s' % (base_branch, base_branch)]]


    def _existing_branches_quick(self) -> List[str]:
        '''Return the names of the existing branches, either local or remote, without altering the repo fields.'''
        branches_out = self.git_exec_blocking_here('branch', '--all', allow_errors=True)
        branches: List[str] = []
        for line in branches_out.split('\n'):
            line = line.strip()
            if not line or line.startswith('* ('):
                continue
            if line.startswith('* '):
                line = line[2:]
            if ' -> ' in line:
                line = line.split(' -> ')[0].strip()
            if line.startswith('remotes/'):
                line = line[len('remotes/'):]
                if line.endswith('/HEAD'):
                    continue
            branches.append(line)
        return branches


    @staticmethod
    def _is_valid_diff_ref_name(ref: str) -> bool:
        '''Return whether the output of git rev-parse is a branch name and not an error message'''
        if not ref or ref == 'HEAD':
            # 'HEAD' means that origin/HEAD does not exist, or that there is no upstream branch
            return False
        # these are the prefixes git uses for its error messages (localized content follows them)
        if any(ref.startswith(error_prefix) for error_prefix in ('fatal:', 'error:', 'warning:')):
            return False
        if '\n' in ref:
            return False
        return True


    def _clean_diff_ref_name(self, ref: str) -> str:
        '''Normalize a reference branch name coming from origin/HEAD or from the remote branches list'''
        if ref.startswith('origin/'):
            ref = ref[len('origin/'):]
        return ref


    def _fill_diff_counts(self, local_cb_diff_done: Callable[[], None]) -> None:
        '''Count the commits ahead/behind between the reference branch and HEAD'''
        # each computation gets its own generation: git runs asynchronously, so an answer for a
        # previous reference branch (or a previous current branch) may arrive after the current one.
        # Such a stale answer must be dropped, or it would overwrite the correct result.
        self.diff_generation += 1
        generation = self.diff_generation
        diff_ref = self.diff_ref_used
        if not diff_ref:
            # auto-detection did not find any reference branch (single branch repository, ...)
            self.diff_state = DiffState.NO_REFERENCE
            self.diff_error = MSG_DIFF_NO_REF
            local_cb_diff_done()
            return

        def local_cb_rev_list_done(repo_name: str, git_exit_code: int, git_output: str) -> None:
            if generation != self.diff_generation:
                # a more recent computation has been requested: this answer is obsolete
                dbg('fill_diff_counts() - dropping stale result for %s (generation %d, current %d)'
                    % (self.name, generation, self.diff_generation))
                return
            if git_exit_code != 0:
                if self.abortBecauseRepoDeleted():
                    return
                dbg('fill_diff_counts() - could not compute diff vs %s for %s: %s'
                    % (diff_ref, self.name, git_output.strip()))
                self.diff_ahead = None
                self.diff_behind = None
                self.diff_state = DiffState.REF_NOT_FOUND
                self.diff_error = MSG_DIFF_REF_NOT_FOUND
            else:
                counts = git_output.split()
                # git rev-list --count --left-right <ref>...HEAD gives: <nb in ref not in HEAD> <nb in HEAD not in ref>
                if len(counts) == 2 and counts[0].isdigit() and counts[1].isdigit():
                    self.diff_behind = int(counts[0])
                    self.diff_ahead = int(counts[1])
                    self.diff_error = ''
                    self.diff_state = DiffState.OK
                else:
                    # unexpected output (git warning, ...): do not crash the whole refresh for a column
                    dbg('fill_diff_counts() - unexpected rev-list output for %s: %r' % (self.name, git_output))
                    self.diff_ahead = None
                    self.diff_behind = None
                    self.diff_state = DiffState.REF_NOT_FOUND
                    self.diff_error = MSG_DIFF_REF_NOT_FOUND
            local_cb_diff_done()

        self.git_exec_async_here(['rev-list', '--count', '--left-right', '%s...HEAD' % diff_ref,
                                  '--'], local_cb_rev_list_done, allow_errors=True)


    def ensure_branches_filled(self, cb_branches_filled_done: Optional[Callable[[str], None]] = None, blocking: bool = False) -> None:
        '''Ensure that fields branch_local and branch_remote are filled.

        If provided, the callback function is called with the name of the repository'''
        dbg('ensure_branches_filled() - %s' % self.name)
        if self.branches_filled:
            if cb_branches_filled_done:
                cb_branches_filled_done(self.name)
            return

        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking
            self.fill_branches(cb_branches_filled_done)
        finally:
            self.force_blocking_git = old_force_blocking_git



    def ensure_all_tags_filled(self, cb_all_tags_filled_done: Optional[Callable[[str], None]] = None, blocking: bool = False) -> None:
        '''Ensure that fields branch_local and branch_remote are filled.

        If provided, the callback function is called with the name of the repository'''
        dbg('ensure_all_tags_filled() - %s' % self.name)
        if self.all_tags_filled:
            if cb_all_tags_filled_done:
                cb_all_tags_filled_done(self.name)
            return

        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking
            self.fill_all_tags(cb_all_tags_filled_done)

        finally:
            self.force_blocking_git = old_force_blocking_git




    def fill_branches(self, cb_branches_filled_done: Optional[Callable[[str], None]] = None) -> None:
        '''Fills fields branch_local and branch_remote are filled.

        If provided, the callback function is called with the name of the repository'''

        def local_cb_fill_branches_done(repo_name: str, git_exit_code: int, git_output: str) -> None:
            self.cb_fill_branches_done(repo_name, git_exit_code, git_output)
            if cb_branches_filled_done:
                cb_branches_filled_done(repo_name)

        # errors possible when repo is deleted
        self.git_exec_async_here(['branch', '--all'], local_cb_fill_branches_done, allow_errors=True)


    def cb_fill_branches_done(self, _repo_name: str, git_exit_code: int, git_output: str) -> None:
        '''Called when [git branch --all] completes'''

        '''Example of output:
  dev
  feat/GF_feature_finish
* feat/improv-misc
  master
  remotes/origin/HEAD -> origin/fix/toto
  remotes/origin/b2
  remotes/origin/dev
  remotes/origin/feat/Clone_from_Project_Configuration_file
  remotes/origin/feat/GF_feature_finish
  
 
        Other example: 
* (HEAD detached at tag1)
  master
        '''

        if git_exit_code != 0:
            self.abortBecauseRepoDeleted()
            return

        self.branches_local = []
        self.branches_remote = []
        for v in git_output.split('\n'):
            v = v.strip()
            if not len(v):
                continue
            if v.startswith('* ('):
                # this is not a branch, just an informative message
                continue
            if v.startswith('* '):
                v = v[2:]
            if ' -> ' in v:
                v = v.split(' -> ')[0].strip()

            if not v.startswith('remotes/'):
                self.branches_local.append(v)
            elif v != 'remotes/origin/HEAD':
                # we skip the HEAD branch for remotes, it is not useful for git usage
                self.branches_remote.append(v[8:])

        self.branches_filled = True


    def fill_all_tags(self, cb_all_tags_filled_done: Optional[Callable[[str], None]] = None) -> None:
        '''Fill the following fields: all_tags'''
        dbg('fill_all_tags() - %s' % self.name)
        if self.last_commit == MSG_NO_COMMIT:
            # no commits means no tags...
            self.all_tags = []
            if cb_all_tags_filled_done:
                cb_all_tags_filled_done(self.name)
            return

        def local_cb_fill_all_tags_done(repo_name: str, git_exit_code: int, git_output: str) -> None:
            self.cb_fill_all_tags_done(repo_name, git_exit_code, git_output)
            if cb_all_tags_filled_done:
                cb_all_tags_filled_done(repo_name)

        self.git_exec_async_here(['tag', '--list', '--sort', 'creatordate'], local_cb_fill_all_tags_done, allow_errors=True)


    def cb_fill_all_tags_done(self, _repo_name: str, git_exit_code: int, git_output: str) -> None:
        if git_exit_code != 0:
            self.abortBecauseRepoDeleted()
            return

        self.all_tags = []
        for v in git_output.split('\n'):
            v = v.strip()
            if not len(v):
                continue

            self.all_tags.append(v)

        self.all_tags_filled = True


    def has_commits_to_push(self) -> bool:
        '''Check if remote synchro has commits to push.

        This is used to check for some git operations invalid when there are commits to push'''
        return 'to push' in self.remote_synchro


    def ensure_files_sha1_filled(self, cb_fill_files_sha1_done: Optional[Callable[[str], None]] = None, blocking: bool = False) -> None:
        '''Ensure that fields files_sha1 is filled.

        If provided, the callback function is called with the name of the repository'''
        dbg('ensure_files_sha1_filled() - %s' % self.name)
        if self.files_sha1_filled:
            if cb_fill_files_sha1_done:
                cb_fill_files_sha1_done(self.name)
            return

        old_force_blocking_git = self.force_blocking_git
        try:
            # force the calls to blocking to make sure information is available after this call
            # opening properties is still not asynchronous
            self.force_blocking_git = blocking
            self.fill_files_sha1(cb_fill_files_sha1_done)

        finally:
            self.force_blocking_git = old_force_blocking_git


    def fill_files_sha1(self, cb_fill_files_sha1_done: Optional[Callable[[str], None]] = None) -> None:
        '''Fill the URL part of the repo: field url and calls the callback if any when done'''
        dbg('fill_files_sha1() - %s' % self.name)

        def local_cb_fill_files_sha1_done(repo_name: str, git_exit_code: int, remote_out: str) -> None:
            self.cb_fill_files_sha1_done(repo_name, git_exit_code, remote_out)
            if cb_fill_files_sha1_done:
                cb_fill_files_sha1_done(self.name)

        # errors possible when repo is deleted
        self.git_exec_async_here(['ls-files', '-s'], local_cb_fill_files_sha1_done, allow_errors=True)


    def cb_fill_files_sha1_done(self, _repo_name: str, git_exit_code: int, git_output: str) -> None:
        if git_exit_code != 0:
            self.abortBecauseRepoDeleted()
            return

        self.files_sha1 = []
        for line in git_output.split('\n'):
            line = line.strip('\t \n')
            if not len(line):
                continue

            _0, sha1, _2, fname, *_3 = line.replace('\t', ' ').split(' ')
            self.files_sha1.append((fname, sha1))

        self.files_sha1.sort()
        self.files_sha1_filled = True



    ##############################################################################
    #
    #          Generic interactions with git
    #
    ##############################################################################


    def git_exec_blocking_here(self, *args: str, allow_errors: bool = False) -> str:
        '''Execute a git command in the context of the current repo.
        Blocks until the command is complete and returns the command output.

        Set allow_errors to True when a failure of the git command is expected and normal
        (for example rev-parse on a branch without upstream): no error dialog will be displayed.
        '''
        if not ExecGit.checkFound():
            return ''

        git_args = ['-C', self.fullpath] + list(args)
        return ExecGit.exec_blocking(git_args, allow_errors=allow_errors)


    def git_exec_async_here(self, args: Sequence[str], cb_git_done: Optional[Callable[[str, int, str], Any]],
                            allow_errors: bool = False) -> None:
        '''Execute git on the current repo with a callback for when the command is over.

        Note that if self.force_blocking_git is True, the call will be turned into
        a blocking call instead of an async call. The callback is called in both situations.

        if allow_errors is False, a message box is displayed if git returns an exit code different than 0. If you
        have your own handling of git errors, set allow_errors to True.
        '''
        git_args = ['-C', self.fullpath] + list(args)

        cb_process_done = None
        if cb_git_done:
            # adapt the callback by including the repo name
            def cb_process_done(git_exit_code: int, git_output: str) -> None:
                cb_git_done(self.name, git_exit_code, git_output)

        if self.force_blocking_git:
            ExecGit.exec_blocking(git_args, allow_errors=allow_errors, callback=cb_process_done)
        else:
            ExecGit.exec_non_blocking(git_args, allow_errors=allow_errors, callback=cb_process_done)



