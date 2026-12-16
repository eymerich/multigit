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

from typing import List, Optional
import logging

from PySide6.QtWidgets import QDialog, QWidget, QVBoxLayout, QFormLayout, QLabel, QComboBox, \
    QCheckBox, QDialogButtonBox
from PySide6.QtCore import Qt

from src.mg_repo_info import MgRepoInfo

logger = logging.getLogger('mg_dialog_git_diff_ref')
dbg = logger.debug

MSG_AUTO_DISABLED_HINT = ('When checked, MultiGit uses the branch the current branch was created from '
                          '(or the remote default branch, or a mainline branch such as main / master / develop).')


class MgDialogGitDiffReferenceBranch(QDialog):
    '''Dialog to choose the branch used as reference for the Diff column.

    The dialog is built programmatically because it is very simple: adding a UI file
    for it would require running the Qt UI compiler for every build.
    '''

    def __init__(self, parent: QWidget, repoInfo: MgRepoInfo) -> None:
        super().__init__(parent)

        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setWindowTitle('Diff reference branch')
        self.setMinimumWidth(460)

        self.comboBoxBranch = QComboBox(self)
        self.checkBoxAuto = QCheckBox('Automatic (fork point / remote default branch / mainline branch)', self)
        self.labelHint = QLabel(MSG_AUTO_DISABLED_HINT, self)
        self.labelHint.setWordWrap(True)

        formLayout = QFormLayout()
        formLayout.addRow('Reference branch :', self.comboBoxBranch)

        buttonBox = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
                                    self)
        buttonBox.accepted.connect(self.accept)
        buttonBox.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(formLayout)
        layout.addWidget(self.checkBoxAuto)
        layout.addWidget(self.labelHint)
        layout.addStretch(1)
        layout.addWidget(buttonBox)

        # Fill the list of possible reference branches: local branches first, then remote branches.
        # ensure_branches_filled() only reads git once (branches_filled cache), and the cache lives as
        # long as the repo: without invalidating it, a branch created since the last read would be
        # missing from the dialog. The dialog is cheap and only opens on user request, so make sure
        # the list is up to date each time.
        repoInfo.branches_filled = False
        repoInfo.ensure_branches_filled(blocking=True)
        for branch in repoInfo.branches_local:
            self.comboBoxBranch.addItem(branch)
        for branch in repoInfo.branches_remote:
            if branch not in repoInfo.branches_local:
                self.comboBoxBranch.addItem(branch)

        currentRef = repoInfo.diff_ref_used
        if currentRef and self.comboBoxBranch.findText(currentRef) == -1:
            # reference branch not in the list (deleted branch, ...), still display it
            self.comboBoxBranch.insertItem(0, currentRef)
        if currentRef:
            self.comboBoxBranch.setCurrentText(currentRef)

        self.checkBoxAuto.setChecked(repoInfo.diff_ref_auto_detected())
        self.checkBoxAuto.toggled.connect(self.slotAutoToggled)
        self.slotAutoToggled(self.checkBoxAuto.isChecked())


    def slotAutoToggled(self, automatic: bool) -> None:
        '''Disable the branch combo box when the reference branch is auto-detected'''
        self.comboBoxBranch.setEnabled(not automatic)
        self.labelHint.setVisible(automatic)


    def selectedDiffRef(self) -> Optional[str]:
        '''Return the reference branch chosen in the dialog, or None for auto-detection'''
        if self.checkBoxAuto.isChecked():
            return None
        branch = self.comboBoxBranch.currentText().strip()
        return branch or None


def runDialogGitDiffReferenceBranch(parent: QWidget, repos: List[MgRepoInfo]) -> Optional[List[MgRepoInfo]]:
    '''Open the dialog to choose the diff reference branch for the given repositories.

    Returns the list of repositories whose reference branch has been modified,
    or None if the user cancelled the dialog.
    '''
    dbg('runDialogGitDiffReferenceBranch()')
    if not repos:
        return None

    # the dialog is filled with the information of the first repository, the choice
    # is then applied to all the repositories
    dialog = MgDialogGitDiffReferenceBranch(parent, repos[0])
    if not dialog.exec():
        # dialog canceled
        return None

    diffRef = dialog.selectedDiffRef()
    changedRepos = []
    for repoInfo in repos:
        if repoInfo.diff_ref == diffRef:
            continue
        repoInfo.set_diff_ref(diffRef)
        changedRepos.append(repoInfo)
    return changedRepos
