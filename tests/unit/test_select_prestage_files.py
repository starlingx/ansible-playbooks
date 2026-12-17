#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

"""Unit tests for select_prestage_files.py (prestage-sw-deploy role).

Each test builds a small dc-vault in a temporary directory (files and index),
calls main() with the same arguments the role passes, and checks the result:
{"files": [...], "release_ids": [...]} or {"error": "..."}.

Run with: python3 -m pytest tests/unit/test_select_prestage_files.py -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from test_helpers import load_module

select_prestage_files = load_module(
    "prestage/prestage-sw-deploy/files",
    "select_prestage_files.py",
    "select_prestage_files",
)
main = select_prestage_files.main
parse_records = select_prestage_files.parse_records
read_index = select_prestage_files._read_index
INDEX_FILENAME = select_prestage_files.INDEX_FILENAME

# File names in the 26.09 vault. Each ISO comes with a .sig.
GA_ISO, GA_SIG = "starlingx-26.09.0.iso", "starlingx-26.09.0.sig"
PP2_ISO, PP2_SIG = "starlingx-26.09.2.iso", "starlingx-26.09.2.sig"
P1 = "starlingx-26.09.1.patch"
P2 = "starlingx-26.09.2.patch"
P10 = "starlingx-26.09.10.patch"
PP3_ISO, PP3_SIG = "starlingx-26.09.3.iso", "starlingx-26.09.3.sig"
P3 = "starlingx-26.09.3.patch"

# Index lines of the 26.09 vault files, as 'dcmanager software upload' writes
# them in index-filename-to-relid.txt:
# file release_id sw_version type sig reboot_required.
GA_ISO_LINE = (
    "starlingx-26.09.0.iso starlingx-26.09.0 26.09.0 ga-iso starlingx-26.09.0.sig N"
)
PP2_ISO_LINE = (
    "starlingx-26.09.2.iso starlingx-26.09.2 26.09.2 prepatched-iso "
    "starlingx-26.09.2.sig Y"
)
P1_LINE = "starlingx-26.09.1.patch starlingx-26.09.1 26.09.1 patch - N"
P2_LINE = "starlingx-26.09.2.patch starlingx-26.09.2 26.09.2 patch - Y"
P10_LINE = "starlingx-26.09.10.patch starlingx-26.09.10 26.09.10 patch - N"
PP3_ISO_LINE = (
    "starlingx-26.09.3.iso starlingx-26.09.3 26.09.3 prepatched-iso "
    "starlingx-26.09.3.sig Y"
)
P3_LINE = "starlingx-26.09.3.patch starlingx-26.09.3 26.09.3 patch - Y"

# Vaults: their index lines. A vault has one ISO per major, and a prepatched
# ISO comes with its .patch.
#   PREPATCHED_VAULT: the prepatched 26.09.2 ISO and its .patch, and the
#                     patches 26.09.1 and 26.09.10.
#   GA_VAULT:         the GA ISO 26.09.0 and the patches 26.09.1, 2 and 10.
#   PREPATCHED_HIGHEST_VAULT: the prepatched ISO is the highest release (26.09.3,
#                     with its .patch), above the patches 26.09.1 and 26.09.2.
PREPATCHED_VAULT = [P1_LINE, PP2_ISO_LINE, P2_LINE, P10_LINE]
GA_VAULT = [GA_ISO_LINE, P1_LINE, P2_LINE, P10_LINE]
PREPATCHED_HIGHEST_VAULT = [P1_LINE, P2_LINE, PP3_ISO_LINE, P3_LINE]

# The system controller runs 26.09.10, so it is no limit for the vault.
SC = "starlingx-26.09.0:deployed,starlingx-26.09.10:deployed"


class VaultTestCase(unittest.TestCase):
    """A temporary dc-vault with a 26.09 directory; tests call main()."""

    def setUp(self):
        self.vault_dir = tempfile.mkdtemp(prefix="dc-vault-")
        self.addCleanup(shutil.rmtree, self.vault_dir, True)
        self.make_vault(PREPATCHED_VAULT)

    @property
    def major_dir(self):
        return os.path.join(self.vault_dir, "26.09")

    def make_vault(self, index_lines):
        """(Re)create the 26.09 directory with its index and the files in it.

        The index is the header and index_lines. The file of each line is
        created, and the .sig of an ISO line (its 5th field).
        """
        shutil.rmtree(self.major_dir, ignore_errors=True)
        os.mkdir(self.major_dir)
        for line in index_lines:
            fields = line.split()
            self.touch(fields[0])
            if fields[4] != "-":
                self.touch(fields[4])
        with open(os.path.join(self.major_dir, INDEX_FILENAME), "w") as f:
            f.write("# file release_id sw_version type sig reboot_required\n")
            f.write("".join(line + "\n" for line in index_lines))

    def touch(self, name):
        open(os.path.join(self.major_dir, name), "w").close()

    def prestage(self, major="26.09", sub="", sc=SC):
        """for_sw_deploy, as the role runs it."""
        return main(
            [
                "--vault-dir", self.vault_dir,
                "--release", major,
                "--sc", sc,
                "--sub", sub,
            ]
        )  # fmt: skip

    def prestage_mp(
        self, release_id, sub="", sc=SC, overrides=None, pre_upgrade_deploy=False
    ):
        """for_sw_deploy_mp, as the role runs it."""
        argv = [
            "--vault-dir", self.vault_dir,
            "--prestage-reason", "for_sw_deploy_mp",
            "--release-id", release_id,
            "--sc", sc,
            "--sub", sub,
        ]  # fmt: skip
        if overrides:
            argv += ["--metapackage-overrides"] + overrides
        if pre_upgrade_deploy:
            argv.append("--pre-upgrade-deploy")
        return main(argv)

    def assertSelected(
        self,
        result,
        files,
        release_ids=None,
        iso_release_id=False,
        release_files=None,
    ):
        """iso_release_id is only checked if given (None: no ISO is sent)."""
        self.assertNotIn("error", result)
        self.assertEqual(result["files"], files)
        if release_ids is not None:
            self.assertEqual(result["release_ids"], release_ids)
        if release_files is not None:
            self.assertEqual(result["release_files"], release_files)
        if iso_release_id is not False:
            self.assertEqual(result["iso_release_id"], iso_release_id)

    def assertError(self, result, *texts):
        self.assertNotIn("files", result)
        for text in texts:
            self.assertIn(text, result["error"])


class TestParseRecords(unittest.TestCase):
    def test_comma_and_newline(self):
        self.assertEqual(
            parse_records(
                "starlingx-26.09.0:Deployed:ISO,starlingx-26.09.1:available:Patch\n"
                "No data"
            ),
            {
                "starlingx-26.09.0": ("deployed", "iso"),
                "starlingx-26.09.1": ("available", "patch"),
            },
        )

    def test_empty(self):
        self.assertEqual(parse_records(""), {})

    def test_record_without_kind(self):
        self.assertEqual(
            parse_records("starlingx-26.09.0:deployed"),
            {"starlingx-26.09.0": ("deployed", None)},
        )


class TestForSwDeploy(VaultTestCase):
    """for_sw_deploy: what is sent depends on the releases of the subcloud."""

    def test_subcloud_without_the_major_gets_the_iso_and_patches_above_it(self):
        result = self.prestage(sub="")
        self.assertSelected(
            result,
            [PP2_ISO, PP2_SIG, P10],
            ["starlingx-26.09.2", "starlingx-26.09.10"],
            iso_release_id="starlingx-26.09.2",
            release_files={
                "starlingx-26.09.2": [PP2_ISO, PP2_SIG],
                "starlingx-26.09.10": [P10],
            },
        )

    def test_subcloud_with_the_major_gets_patches_and_no_iso(self):
        # The GA vault has no ISO above the subcloud's release.
        self.make_vault(GA_VAULT)
        result = self.prestage(
            sub="starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed:patch"
        )
        self.assertSelected(result, [P2, P10], iso_release_id=None)

    def test_prepatched_iso_is_not_sent_to_a_subcloud_running_the_major(self):
        # 26.09.0 deployed or unavailable: no ISO of 26.09; the .patch of
        # 26.09.2, which came with the ISO, is sent.
        self.make_vault([PP2_ISO_LINE, P2_LINE])
        for state in ("deployed", "unavailable"):
            with self.subTest(state=state):
                result = self.prestage(sub="starlingx-26.09.0:%s:iso" % state)
                self.assertSelected(result, [P2], iso_release_id=None)

    def test_prepatched_iso_at_the_subcloud_release_is_not_sent(self):
        self.make_vault([PP2_ISO_LINE, P2_LINE, P10_LINE])
        result = self.prestage(sub="starlingx-26.09.2:deployed:iso")
        self.assertSelected(result, [P10], iso_release_id=None)

    def test_overrides_never_get_the_prepatched_iso(self):
        # for_sw_deploy_mp with overrides is patching only. The subcloud runs
        # 26.09.0 and needs release_id 26.09.1 and the override's 26.09.10: the
        # patches above 26.09.0 up to 26.09.10 (PREPATCHED_VAULT), no ISO.
        result = self.prestage_mp(
            "starlingx-26.09.1",
            sub="starlingx-26.09.0:deployed:iso",
            overrides=["etcd-3.5.26_26.09.10"],
        )
        self.assertSelected(result, [P1, P2, P10], iso_release_id=None)

    def test_patches_are_ordered_by_number_not_by_text(self):
        # 26.09.10 is above 26.09.2.
        self.make_vault(GA_VAULT)
        result = self.prestage(sub="starlingx-26.09.0:deployed:iso")
        self.assertSelected(result, [P1, P2, P10])

    def test_three_digit_patch_level(self):
        self.make_vault(
            PREPATCHED_VAULT
            + ["starlingx-26.09.100.patch starlingx-26.09.100 26.09.100 patch - N"]
        )
        result = self.prestage(
            sub="starlingx-26.09.0:deployed:iso,starlingx-26.09.10:deployed:patch"
        )
        self.assertSelected(result, ["starlingx-26.09.100.patch"])
        result = self.prestage(sub="")
        self.assertSelected(
            result, [PP2_ISO, PP2_SIG, P10, "starlingx-26.09.100.patch"]
        )

    def test_ga_vault_sends_the_ga_iso_with_its_sig(self):
        self.make_vault(GA_VAULT)
        self.assertSelected(
            self.prestage(),
            [GA_ISO, GA_SIG, P1, P2, P10],
            iso_release_id="starlingx-26.09.0",
        )

    def test_nothing_to_send(self):
        result = self.prestage(
            sub="starlingx-26.09.0:deployed:iso,starlingx-26.09.10:deployed:patch"
        )
        self.assertSelected(result, [], [], iso_release_id=None)


class TestSubcloudReleasesPrepatchedVault(VaultTestCase):
    """for_sw_deploy, PREPATCHED_VAULT: prepatched 26.09.2 ISO, patches .1 .2 .10.

    Each test: what the subcloud has (--sub) -> the files sent.
    A subcloud has one ISO per major: the 26.09.2 ISO only goes to a subcloud
    without 26.09. A subcloud with 26.09 gets the patches above its release.
    """

    def check(self, sub, files):
        self.assertSelected(self.prestage(sub=sub), files)

    # No release of 26.09 on the subcloud ('software list --release 26.09' only
    # lists 26.09 releases): the ISO and the patch above it.

    def test_nothing_of_the_major(self):
        self.check("", [PP2_ISO, PP2_SIG, P10])

    # Deployed (or deployed-partial, or unavailable) releases below 26.09.2:
    # the patches above the subcloud's release, no ISO.

    def test_ga_deployed(self):
        self.check("starlingx-26.09.0:deployed:iso", [P1, P2, P10])

    def test_ga_unavailable(self):
        self.check("starlingx-26.09.0:unavailable:iso", [P1, P2, P10])

    def test_ga_uploaded(self):
        self.check("starlingx-26.09.0:available:iso", [P1, P2, P10])

    def test_ga_and_a_patch_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed:patch",
            [P2, P10],
        )

    def test_patch_deployed_partial(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed-partial:patch",
            [P2, P10],
        )

    def test_patch_unavailable(self):
        # After an upgrade to a higher major, the 26.09 releases are unavailable.
        self.check(
            "starlingx-26.09.0:unavailable:iso,starlingx-26.09.1:unavailable:patch",
            [P2, P10],
        )

    def test_ga_deployed_and_a_patch_uploaded(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:available:patch",
            [P2, P10],
        )

    def test_ga_deployed_and_the_highest_patch_uploaded(self):
        # 26.09.10 is already on the subcloud: not sent again.
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.10:available:patch",
            [P1, P2],
        )

    # The subcloud already has 26.09.2 or higher: no ISO, the patches above.

    def test_prepatched_iso_deployed(self):
        self.check("starlingx-26.09.2:deployed:iso", [P10])

    def test_prepatched_iso_uploaded(self):
        self.check("starlingx-26.09.2:available:iso", [P10])

    def test_prepatched_iso_and_the_highest_patch_uploaded(self):
        self.check(
            "starlingx-26.09.2:available:iso,starlingx-26.09.10:available:patch", []
        )

    def test_highest_patch_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.10:deployed:patch", []
        )

    def test_deployed_release_not_in_the_vault(self):
        # 26.09.5 is above the ISO: the patches above 26.09.5.
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.5:deployed:patch", [P10]
        )

    def test_uploaded_release_without_kind_is_an_error(self):
        for sub in (
            "starlingx-26.09.2:available",
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:available",
        ):
            with self.subTest(sub):
                self.assertError(self.prestage(sub=sub), "Cannot tell")


class TestSubcloudReleasesPrepatchedHighestVault(VaultTestCase):
    """for_sw_deploy, PREPATCHED_HIGHEST_VAULT: the prepatched 26.09.3 ISO (with
    its .patch) is the highest release; the patches 26.09.1 and .2 are below it.

    Each test: what the subcloud has (--sub) -> the files sent.
    The patches 26.09.1 and 26.09.2 are below the ISO, and the .patch 26.09.3
    is the ISO's own: none of them is sent with the ISO.
    """

    def setUp(self):
        super().setUp()
        self.make_vault(PREPATCHED_HIGHEST_VAULT)

    def check(self, sub, files):
        self.assertSelected(self.prestage(sub=sub), files)

    def test_nothing_of_the_major(self):
        # Only the ISO: the patches up to 26.09.3 are in it.
        result = self.prestage(sub="")
        self.assertSelected(
            result,
            [PP3_ISO, PP3_SIG],
            ["starlingx-26.09.3"],
            iso_release_id="starlingx-26.09.3",
            release_files={"starlingx-26.09.3": [PP3_ISO, PP3_SIG]},
        )

    def test_ga_deployed(self):
        # No ISO to a subcloud with the major: the patches up to 26.09.3,
        # including the .patch that came with the ISO.
        self.check("starlingx-26.09.0:deployed:iso", [P1, P2, P3])

    def test_ga_and_a_patch_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed:patch",
            [P2, P3],
        )

    def test_patch_below_the_iso_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.2:deployed:patch", [P3]
        )

    def test_ga_deployed_and_the_iso_patch_uploaded(self):
        # 26.09.3 is already on the subcloud: not sent again.
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.3:available:patch",
            [P1, P2],
        )

    def test_ga_deployed_and_the_iso_patch_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.3:deployed:patch", []
        )

    def test_prepatched_iso_deployed(self):
        self.check("starlingx-26.09.3:deployed:iso", [])

    def test_prepatched_iso_uploaded(self):
        self.check("starlingx-26.09.3:available:iso", [])

    def test_prepatched_iso_unavailable(self):
        self.check("starlingx-26.09.3:unavailable:iso", [])


class TestSubcloudReleasesGaVault(VaultTestCase):
    """for_sw_deploy, GA_VAULT: GA 26.09.0 ISO, patches 26.09.1, .2 and .10.

    Each test: what the subcloud has (--sub) -> the files sent.
    A subcloud with 26.09 never gets the GA ISO (it is not above any 26.09
    release): it gets the patches above its release.
    """

    def setUp(self):
        super().setUp()
        self.make_vault(GA_VAULT)

    def check(self, sub, files):
        self.assertSelected(self.prestage(sub=sub), files)

    # No release of 26.09 on the subcloud: the GA ISO and all the patches.

    def test_nothing_of_the_major(self):
        self.check("", [GA_ISO, GA_SIG, P1, P2, P10])

    # The subcloud has 26.09: the patches above its release.

    def test_ga_deployed(self):
        self.check("starlingx-26.09.0:deployed:iso", [P1, P2, P10])

    def test_ga_unavailable(self):
        self.check("starlingx-26.09.0:unavailable:iso", [P1, P2, P10])

    def test_ga_uploaded(self):
        self.check("starlingx-26.09.0:available:iso", [P1, P2, P10])

    def test_ga_and_a_patch_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed:patch",
            [P2, P10],
        )

    def test_patch_deployed_partial(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed-partial:patch",
            [P2, P10],
        )

    def test_patch_unavailable(self):
        self.check(
            "starlingx-26.09.0:unavailable:iso,starlingx-26.09.1:unavailable:patch",
            [P2, P10],
        )

    def test_ga_deployed_and_a_patch_uploaded(self):
        # 26.09.1 is already on the subcloud: not sent again.
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:available:patch",
            [P2, P10],
        )

    def test_ga_deployed_and_the_highest_patch_uploaded(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.10:available:patch",
            [P1, P2],
        )

    def test_prepatched_iso_deployed(self):
        self.check("starlingx-26.09.2:deployed:iso", [P10])

    def test_highest_patch_deployed(self):
        self.check(
            "starlingx-26.09.0:deployed:iso,starlingx-26.09.10:deployed:patch", []
        )


class TestSubRecords(VaultTestCase):
    """How --sub is read (PREPATCHED_VAULT). Each test: --sub -> the files sent."""

    def check(self, sub, files):
        self.assertSelected(self.prestage(sub=sub), files)

    def test_records_separated_by_newlines(self):
        # Read as: 26.09.0 deployed, 26.09.1 uploaded.
        self.check(
            "starlingx-26.09.0:deployed:iso\nstarlingx-26.09.1:available:patch",
            [P2, P10],
        )

    def test_state_and_kind_in_capitals(self):
        # 'software list' may print capitals. Read as 26.09.2 available iso, the
        # same as test_prepatched_iso_uploaded: only the patch above it.
        self.check("starlingx-26.09.2:Available:ISO", [P10])

    def test_line_that_is_not_a_record(self):
        # 'No releases found' is ignored: the subcloud has nothing of 26.09.
        self.check("No releases found", [PP2_ISO, PP2_SIG, P10])


class TestSystemController(VaultTestCase):
    """The major of the vault must not be above the major of the controller."""

    def test_patch_level_of_the_controller_is_not_a_limit(self):
        result = self.prestage(
            sc="starlingx-26.09.0:deployed,starlingx-26.09.1:deployed"
        )
        self.assertSelected(result, [PP2_ISO, PP2_SIG, P10])

    def test_the_major_is_that_of_the_highest_deployed_release(self):
        # The system controller runs 26.09 (26.03 is unavailable), so the 26.09
        # vault can be prestaged. Default PREPATCHED_VAULT; the subcloud has no
        # 26.09 release, so it gets the ISO and the patch above it.
        result = self.prestage(
            sub="",
            sc="starlingx-26.03.0:unavailable,starlingx-26.03.5:unavailable,"
            "starlingx-26.09.0:deployed,starlingx-26.09.1:deployed",
        )
        self.assertSelected(result, [PP2_ISO, PP2_SIG, P10])

    def test_newer_major_is_no_limit(self):
        self.assertSelected(
            self.prestage(sc="starlingx-26.12.0:deployed,starlingx-26.12.2:deployed"),
            [PP2_ISO, PP2_SIG, P10],
        )

    def test_newer_major_ignores_the_other_states_of_older_releases(self):
        result = self.prestage(
            sc="starlingx-26.12.0:deployed,starlingx-26.09.0:unavailable"
        )
        self.assertSelected(result, [PP2_ISO, PP2_SIG, P10])

    def test_older_major_is_an_error(self):
        self.assertError(
            self.prestage(sc="starlingx-26.03.0:deployed,starlingx-26.03.5:deployed"),
            "above the major 26.03",
        )

    def test_deployed_partial_is_not_deployed(self):
        self.assertError(
            self.prestage(sc="starlingx-26.09.0:deployed-partial"),
            "No deployed release",
        )

    def test_no_deployed_release_is_an_error(self):
        self.assertError(
            self.prestage(sc="starlingx-26.09.0:available"), "No deployed release"
        )


class TestVaultErrors(VaultTestCase):
    def test_file_of_another_major_is_an_error(self):
        self.make_vault(
            PREPATCHED_VAULT
            + ["starlingx-26.12.1.patch starlingx-26.12.1 26.12.1 patch - N"]
        )
        self.assertError(
            self.prestage(), "starlingx-26.12.1.patch", "not of the major 26.09"
        )

    def test_file_not_in_the_index_is_skipped(self):
        # A file left in the vault without an index line is not sent.
        self.touch("stray.patch")
        self.assertSelected(self.prestage(), [PP2_ISO, PP2_SIG, P10])

    def test_vault_with_only_files_not_in_the_index_is_an_error(self):
        self.make_vault([])
        self.touch("stray.patch")
        self.assertError(
            self.prestage(), "No .iso or .patch file of the dc-vault index"
        )

    def test_iso_without_sig_is_an_error(self):
        os.remove(os.path.join(self.major_dir, PP2_SIG))
        self.assertError(self.prestage(), "%s has no %s" % (PP2_ISO, PP2_SIG))

    def test_missing_major_directory_is_an_error(self):
        self.assertError(self.prestage(major="26.10"), "does not exist")

    def test_vault_without_iso_or_patch_is_an_error(self):
        self.make_vault([])
        self.assertError(self.prestage(), "No .iso or .patch file")

    def test_vault_without_iso_is_an_error(self):
        self.make_vault([P1_LINE, P2_LINE])
        self.assertError(
            self.prestage(sc="starlingx-26.09.0:deployed,starlingx-26.09.2:deployed"),
            "no GA or prepatched ISO",
        )

    def test_unknown_type_is_an_error(self):
        self.make_vault(PREPATCHED_VAULT)
        self.touch("starlingx-26.09.3.patch")
        self.add_index_line("starlingx-26.09.3.patch starlingx-26.09.3 26.09.3 rpm - N")
        self.assertError(
            self.prestage(),
            "Unexpected release info of starlingx-26.09.3.patch: type rpm",
        )

    def test_release_id_without_a_version_is_an_error(self):
        self.touch("starlingx-26.09.3.patch")
        self.add_index_line("starlingx-26.09.3.patch starlingx 26.09.3 patch - N")
        self.assertError(
            self.prestage(), "Unexpected release info of starlingx-26.09.3.patch"
        )

    def test_bad_index_line_is_an_error(self):
        self.add_index_line("starlingx-26.09.3.patch starlingx-26.09.3 26.09.3")
        self.assertError(self.prestage(), "Bad line in the dc-vault index")

    def test_index_line_without_reboot_required_is_an_error(self):
        self.add_index_line("starlingx-26.09.3.patch starlingx-26.09.3 26.09.3 patch -")
        self.assertError(self.prestage(), "Bad line in the dc-vault index")

    def test_missing_index_is_an_error(self):
        os.remove(os.path.join(self.major_dir, INDEX_FILENAME))
        self.assertError(self.prestage(), "Cannot read the dc-vault index")

    def add_index_line(self, line):
        with open(os.path.join(self.major_dir, INDEX_FILENAME), "a") as f:
            f.write(line + "\n")


class TestArguments(VaultTestCase):
    def test_release_id_must_be_a_major(self):
        self.assertError(
            self.prestage(major="26.09.1"), "--release 26.09.1", "not a major"
        )

    def test_release_id_is_required(self):
        result = main(["--vault-dir", self.vault_dir, "--sc", SC, "--sub", ""])
        self.assertError(result, "--release (the major")

    def test_mp_requires_release_id(self):
        result = main(
            ["--vault-dir", self.vault_dir, "--prestage-reason", "for_sw_deploy_mp"]
        )
        self.assertError(result, "requires --release-id")

    def test_for_sw_deploy_ignores_the_mp_arguments(self):
        result = main(
            [
                "--vault-dir", self.vault_dir,
                "--release", "26.09",
                "--release-id", "starlingx-26.09.1",
                "--sc", SC,
                "--sub", "",
                "--pre-upgrade-deploy",
                "--metapackage-overrides", "etcd-3.5.26_26.09.1",
            ]
        )  # fmt: skip
        self.assertSelected(result, [PP2_ISO, PP2_SIG, P10])

    def test_default_vault_dir(self):
        # Without --vault-dir the role's vault is used.
        with mock.patch.object(select_prestage_files, "load_releases") as load:
            load.side_effect = select_prestage_files.PrestageError("stop")
            main(["--release", "26.09", "--sc", SC])
        self.assertEqual(
            load.call_args[0][0], os.path.join("/opt/dc-vault/software", "26.09")
        )

    def test_any_exception_is_an_error(self):
        with mock.patch.object(
            select_prestage_files, "select", side_effect=RuntimeError("boom")
        ):
            result = self.prestage()
        self.assertEqual(result, {"error": "Unexpected RuntimeError: boom"})


class TestMetapackageOverrides(VaultTestCase):
    """for_sw_deploy_mp with --metapackage-overrides.

    --metapackage-overrides only applies to patching: the subcloud must run the
    major of --release-id, and no ISO is sent. The release of each override (the
    suffix of its id) must be on the subcloud after the upload, and nothing above
    the highest one is sent.
    """

    def test_subcloud_without_the_major_is_an_error(self):
        result = self.prestage_mp(
            "starlingx-26.09.0", overrides=["etcd-3.5.26_26.09.2"]
        )
        self.assertError(
            result, "only applies to patching", "no deployed release of 26.09"
        )

    def test_available_release_of_the_major_is_not_running_it(self):
        result = self.prestage_mp(
            "starlingx-26.09.1",
            sub="starlingx-26.09.0:available:iso",
            overrides=["etcd-3.5.26_26.09.10"],
        )
        self.assertError(result, "no deployed release of 26.09")

    def test_ga_vault_sends_only_up_to_the_override(self):
        self.make_vault(GA_VAULT)
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:deployed:iso",
            overrides=["etcd-3.5.26_26.09.1"],
        )
        self.assertSelected(result, [P1])

    def test_subcloud_with_the_major_gets_patches_up_to_the_highest_override(self):
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:deployed:iso",
            overrides=["etcd-3.5.26_26.09.1", "k8s-1.34.8-kubelet_26.09.2"],
        )
        self.assertSelected(result, [P1, P2])

    def test_override_release_already_on_the_subcloud(self):
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:deployed:iso,starlingx-26.09.2:deployed:patch",
            overrides=["etcd-3.5.26_26.09.2"],
        )
        # A deployed 26.09.2 covers the releases below it, so 26.09.1 is not sent.
        self.assertSelected(result, [])

    def test_prepatched_iso_above_release_id_is_an_error(self):
        # The subcloud was deployed with the prepatched 26.09.2: patching it to
        # 26.09.1 is not possible, a prepatched ISO is for_sw_deploy.
        result = self.prestage_mp(
            "starlingx-26.09.1",
            sub="starlingx-26.09.2:deployed:iso",
            overrides=["etcd-3.5.26_26.09.10"],
        )
        self.assertError(
            result, "only applies to patching", "prepatched ISO release 26.09.2"
        )

    def test_prepatched_iso_at_or_below_release_id_is_patched(self):
        result = self.prestage_mp(
            "starlingx-26.09.2",
            sub="starlingx-26.09.2:deployed:iso",
            overrides=["etcd-3.5.26_26.09.10"],
        )
        self.assertSelected(result, [P10])

    def test_override_release_not_in_the_vault_is_an_error(self):
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:deployed:iso",
            overrides=["etcd-3.5.26_26.09.1", "etcd-3.5.26_26.09.11"],
        )
        self.assertError(
            result,
            "26.09.11",
            "metapackage etcd-3.5.26_26.09.11",
            "not in the dc-vault",
        )

    def test_release_only_inside_the_prepatched_iso_is_an_error(self):
        # 26.09.1 is only inside the prepatched 26.09.2 ISO, and an ISO is not
        # sent to a subcloud that already has 26.09.
        self.make_vault([PP2_ISO_LINE, P2_LINE])
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:deployed:iso",
            overrides=["etcd-3.5.26_26.09.1"],
        )
        self.assertError(result, "would not be prestaged")

    def test_override_from_the_prepatched_release_is_sent_as_its_patch(self):
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:deployed:iso",
            overrides=["etcd-3.5.26_26.09.2"],
        )
        self.assertSelected(result, [P1, P2])

    def test_release_id_not_in_the_vault_is_an_error(self):
        result = self.prestage_mp(
            "starlingx-26.09.11",
            sub="starlingx-26.09.0:deployed:iso,starlingx-26.09.10:deployed:patch",
            overrides=["etcd-3.5.26_26.09.12"],
        )
        self.assertError(result, "--release-id starlingx-26.09.11")

    def test_override_equal_to_release_id_is_an_error(self):
        result = self.prestage_mp(
            "starlingx-26.09.1", overrides=["etcd-3.5.26_26.09.1"]
        )
        self.assertError(result, "above --release-id")

    def test_override_below_release_id_is_an_error(self):
        result = self.prestage_mp(
            "starlingx-26.09.2",
            overrides=["etcd-3.5.26_26.09.10", "distcloud_26.09.1"],
        )
        self.assertError(result, "distcloud_26.09.1")

    def test_override_of_another_major_is_an_error(self):
        result = self.prestage_mp("starlingx-26.09.0", overrides=["distcloud_26.12.1"])
        self.assertError(result, "not of the major")

    def test_release_id_without_a_version_is_an_error(self):
        result = self.prestage_mp("starlingx", overrides=["etcd-3.5.26_26.09.1"])
        self.assertError(result, "Cannot get the release version of starlingx")

    def test_override_without_a_release_version_is_an_error(self):
        result = self.prestage_mp("starlingx-26.09.0", overrides=["base"])
        self.assertError(result, "Cannot get the release version")

    def test_overrides_and_pre_upgrade_deploy_together_are_an_error(self):
        result = self.prestage_mp(
            "starlingx-26.09.0",
            overrides=["etcd-3.5.26_26.09.1"],
            pre_upgrade_deploy=True,
        )
        self.assertError(result, "exactly one")

    def test_neither_overrides_nor_pre_upgrade_deploy_is_an_error(self):
        self.assertError(self.prestage_mp("starlingx-26.09.0"), "exactly one")


class TestPreUpgradeDeploy(VaultTestCase):
    """for_sw_deploy_mp with --pre-upgrade-deploy: nothing above --release-id."""

    def test_ga_release_id(self):
        self.make_vault(GA_VAULT)
        result = self.prestage_mp("starlingx-26.09.0", pre_upgrade_deploy=True)
        self.assertSelected(
            result,
            [GA_ISO, GA_SIG],
            ["starlingx-26.09.0"],
            iso_release_id="starlingx-26.09.0",
        )

    def test_ga_release_id_with_only_a_prepatched_iso_is_an_error(self):
        # Nothing above 26.09.0 is sent, and the only ISO is 26.09.2.
        result = self.prestage_mp("starlingx-26.09.0", pre_upgrade_deploy=True)
        self.assertError(result, "no GA or prepatched ISO at or below 26.09.0")

    def test_prepatched_release_id(self):
        result = self.prestage_mp("starlingx-26.09.2", pre_upgrade_deploy=True)
        self.assertSelected(result, [PP2_ISO, PP2_SIG])

    def test_patch_release_id_is_an_error(self):
        # 26.09.1 is a patch: neither a major nor a prepatched release.
        result = self.prestage_mp("starlingx-26.09.1", pre_upgrade_deploy=True)
        self.assertError(result, "major release or a prepatched release")

    def test_subcloud_with_the_major_gets_the_patches_up_to_release_id(self):
        # The subcloud already has a 26.09 ISO, so the 26.09.2 ISO is not sent;
        # the patches up to release_id are.
        result = self.prestage_mp(
            "starlingx-26.09.2",
            sub="starlingx-26.09.0:deployed:iso",
            pre_upgrade_deploy=True,
        )
        self.assertSelected(result, [P1, P2], iso_release_id=None)

    def test_iso_at_or_below_an_unavailable_release_is_not_sent(self):
        result = self.prestage(
            sub="starlingx-26.09.0:unavailable:iso,"
            "starlingx-26.09.2:unavailable:patch"
        )
        self.assertSelected(result, [P10], iso_release_id=None)

    def test_uploaded_iso_gets_no_other_iso(self):
        # Nothing deployed, the GA ISO and 26.09.10 uploaded: one ISO per
        # major, so the prepatched ISO is not sent; the patches above 26.09.0
        # (26.09.10 is already there).
        self.make_vault([P1_LINE, PP2_ISO_LINE, P2_LINE, P10_LINE])
        result = self.prestage(
            sub="starlingx-26.09.0:available:iso,starlingx-26.09.10:available:patch"
        )
        self.assertSelected(result, [P1, P2], iso_release_id=None)

    def test_release_id_already_on_the_subcloud_sends_nothing(self):
        result = self.prestage_mp(
            "starlingx-26.09.2",
            sub="starlingx-26.09.2:deployed:iso",
            pre_upgrade_deploy=True,
        )
        self.assertSelected(result, [])

    def test_release_id_uploaded_before_a_major_upgrade_sends_nothing(self):
        # The ISO is uploaded (available), the major is not deployed yet:
        # 'software deploy prestage <release_id>' only needs it available.
        self.make_vault(GA_VAULT)
        result = self.prestage_mp(
            "starlingx-26.09.0",
            sub="starlingx-26.09.0:available:iso",
            pre_upgrade_deploy=True,
        )
        self.assertSelected(result, [])

    def test_release_id_not_in_the_vault_is_an_error(self):
        result = self.prestage_mp("starlingx-26.09.11", pre_upgrade_deploy=True)
        self.assertError(result, "26.09.11")


class TestReadIndex(unittest.TestCase):
    """_read_index is the only code that knows the format of the index."""

    INDEX_TEXT = (
        "# file release_id sw_version type sig reboot_required\n"
        "starlingx-27.03.0.iso starlingx-27.03.0 27.03.0 ga-iso "
        "starlingx-27.03.0.sig N\n"
        "starlingx-27.03.1.patch starlingx-27.03.1 27.03.1 patch - N\n"
        "starlingx-27.03.2.iso starlingx-27.03.2 27.03.2 prepatched-iso "
        "starlingx-27.03.2.sig Y\n"
    )

    @staticmethod
    def info(file, version, file_type, prepatched):
        return {
            "file": file,
            "type": file_type,
            "release_id": "starlingx-" + version,
            "sw_version": version,
            "prepatched_iso": prepatched,
        }

    def setUp(self):
        self.vault = tempfile.mkdtemp(prefix="dc-vault-")
        self.addCleanup(shutil.rmtree, self.vault, True)

    def write(self, text):
        with open(os.path.join(self.vault, INDEX_FILENAME), "w") as f:
            f.write(text)

    def test_maps_each_line_to_the_release_info(self):
        self.write(self.INDEX_TEXT)
        self.assertEqual(
            read_index(self.vault),
            {
                "starlingx-27.03.0.iso": self.info(
                    "starlingx-27.03.0.iso", "27.03.0", "iso", False
                ),
                "starlingx-27.03.1.patch": self.info(
                    "starlingx-27.03.1.patch", "27.03.1", "patch", None
                ),
                "starlingx-27.03.2.iso": self.info(
                    "starlingx-27.03.2.iso", "27.03.2", "iso", True
                ),
            },
        )

    def test_any_whitespace_separates_the_fields(self):
        # A tab and several spaces in a line; a comment and a blank line.
        self.write(
            "# file release_id sw_version type sig reboot_required\n"
            "starlingx-27.03.1.patch\tstarlingx-27.03.1   27.03.1 patch  -  N\n"
            "\n"
            "# a comment\n"
        )
        self.assertEqual(list(read_index(self.vault)), ["starlingx-27.03.1.patch"])

    def test_unknown_type_is_kept_for_the_caller_to_reject(self):
        self.write("x.patch starlingx-27.03.1 27.03.1 rpm - N\n")
        self.assertEqual(read_index(self.vault)["x.patch"]["type"], "rpm")

    def test_line_without_6_fields_is_an_error(self):
        self.write(self.INDEX_TEXT + "odd.patch starlingx-27.03.3 27.03.3\n")
        with self.assertRaisesRegex(
            select_prestage_files.PrestageError, "Bad line in the dc-vault index"
        ):
            read_index(self.vault)

    def test_line_with_5_fields_is_an_error(self):
        # The format before reboot_required was added.
        self.write("x.patch starlingx-27.03.1 27.03.1 patch -\n")
        with self.assertRaisesRegex(
            select_prestage_files.PrestageError, "Bad line in the dc-vault index"
        ):
            read_index(self.vault)

    def test_missing_index_is_an_error(self):
        with self.assertRaisesRegex(
            select_prestage_files.PrestageError, "Cannot read the dc-vault index"
        ):
            read_index(self.vault)


if __name__ == "__main__":
    unittest.main()
