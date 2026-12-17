#!/usr/bin/env python3
#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#
# Select the dc-vault files to prestage to a subcloud for software deploy.
#
# The files that can be prestaged are those in the dc-vault directory of the
# major, /opt/dc-vault/software/MM.mm. The release of each file comes from the
# index that 'dcmanager software upload' writes there (index-filename-to-relid.txt).
# Only _read_index() knows the format of the index. The vault holds one ISO
# (GA or prepatched) and all the .patch files of the major. An ISO is sent
# with the .sig of the same base name.
#
# Inputs:
#   --prestage-reason  for_sw_deploy (default) or for_sw_deploy_mp.
#   --release  for_sw_deploy: the major version (MM.mm) to prestage, for
#              example 26.10. The dc-vault directory is then
#              /opt/dc-vault/software/MM.mm. Required for for_sw_deploy and
#              not used by for_sw_deploy_mp.
#   --release-id  for_sw_deploy_mp: the product release (<name>-MM.mm.ppp,
#              for example starlingx-26.10.2) given to
#              'software deploy prestage <release-id>' after the upload. That
#              command needs the release on the subcloud (available or
#              deployed), so the selection makes sure that it is uploaded. The
#              major of the release selects the dc-vault directory.
#   --metapackage-overrides  for_sw_deploy_mp: the metapackage releases given
#              to 'software deploy prestage <release-id>
#              --metapackage-overrides'. Their ids end with the release they
#              are in (<component>_MM.mm.ppp, for example
#              etcd-3.5.26_26.10.2). Those releases must be on the subcloud
#              after the upload, so they are selected too, and nothing above
#              the highest of them is sent. A release-id MM.mm.x only accepts
#              overrides from MM.mm.y, with y greater than x. Overrides only
#              apply to patching: it is an error if the subcloud has no
#              deployed (or deployed-partial) release of the major, or if it
#              was deployed with a prepatched ISO release above --release-id.
#              A prepatched ISO or a major upgrade is for_sw_deploy.
#   --pre-upgrade-deploy  for_sw_deploy_mp: the pre-upgrade-deploy
#              metapackages are those of --release-id, so nothing above it is
#              sent. --release-id must be a major or a prepatched release.
#              Exactly one of --metapackage-overrides and
#              --pre-upgrade-deploy is required for for_sw_deploy_mp.
#   --sc       '<release>:<state>' records from 'software list' on the system
#              controller (without the SystemController region), all its
#              releases, separated by commas or newlines, for example
#              "starlingx-26.09.0:deployed,starlingx-26.09.4:deployed".
#   --vault-dir  The dc-vault software directory, with one MM.mm directory per
#              major. Default /opt/dc-vault/software. Only tests change it.
#   --sub      '<release>:<state>:<kind>' records from
#              'software list --release MM.mm' on the subcloud, separated by
#              commas or newlines. The role adds the kind of every release:
#              iso for the GA release (MM.mm.0) or a release with
#              prepatched_iso True in 'software show', patch for the others.
#              The kind is only used for available releases (an uploaded
#              patch alone does not make the major); it is optional for the
#              other states. For example:
#                "starlingx-26.09.0:deployed:iso,starlingx-26.09.1:deployed:patch"
#                  the GA 26.09.0 and the patch 26.09.1 deployed;
#                "starlingx-26.09.3:deployed:iso,starlingx-26.09.4:available:patch"
#                  the prepatched 26.09.3 deployed, the patch 26.09.4 uploaded;
#                "starlingx-26.09.0:available:iso"
#                  the GA ISO 26.09.0 uploaded, nothing deployed;
#                "starlingx-26.09.3:available:iso,starlingx-26.09.4:available:patch"
#                  the prepatched ISO 26.09.3 and the patch 26.09.4 uploaded,
#                  nothing deployed.
#              It is empty if the subcloud has no release of the major.
#
# Selection:
#   - The files that can be prestaged are those in the dc-vault index. They
#     must all be of the major (MM.mm) of the directory.
#   - Only the highest deployed release of the system controller matters, with
#     its major (26.10.2 -> 26.10). It is an error if the major of the
#     dc-vault is above it.
#   - The subcloud has the major if it has a deployed, deployed-partial or
#     unavailable release of it (for example 26.10.0 or 26.10.1), or an
#     available GA (26.10.0) or prepatched (26.10.2) ISO release (kind iso in
#     --sub). An available patch alone does not make the major.
#   - A subcloud has one ISO per major: a subcloud with the major never gets
#     another ISO (GA or prepatched) of it.
#   - Subcloud without the major: the highest ISO (GA or prepatched) and the
#     patches above it.
#   - Subcloud with the major: the patches above its highest deployed,
#     deployed-partial or unavailable release (above its available ISO
#     release if none is deployed), and no ISO.
#   - Releases already available on the subcloud are not sent again.
#   - for_sw_deploy_mp with overrides: the subcloud must run the major (see
#     --metapackage-overrides), so no ISO is sent. --release-id and the release
#     of every override must be on the subcloud after the upload: already
#     there, or sent. It is an error if one is not in the dc-vault, or is in it
#     but would not be sent.
#   - for_sw_deploy_mp with --pre-upgrade-deploy: as above, an ISO is sent if
#     the subcloud has no release of the major (a major upgrade).
#
# Emits JSON on stdout (logs go to stderr), with the files and the release ids
# in version order, release_files (the files of each release id, ISO with its
# .sig), and iso_release_id, the release of the ISO sent (null if no
# ISO is sent), or {"error": "<reason>"} when the files cannot be selected.
#
# Example 1, for_sw_deploy. The subcloud runs 26.03, so it has no release of
# 26.09: the role lists only the releases of 26.09 on the subcloud
# ('software list --release 26.09'), and --sub is empty. The system
# controller runs 26.09.4. The vault /opt/dc-vault/software/26.09 has the
# prepatched ISO 26.09.3 with its .sig, and the patches 26.09.1 to 26.09.5:
#   select_prestage_files.py --release 26.09 \
#       --sc "starlingx-26.09.0:deployed,starlingx-26.09.3:deployed,\
#             starlingx-26.09.4:deployed" \
#       --sub ""
#   {"files": ["starlingx-26.09.3.iso", "starlingx-26.09.3.sig",
#              "starlingx-26.09.4.patch", "starlingx-26.09.5.patch"],
#    "release_ids": ["starlingx-26.09.3", "starlingx-26.09.4",
#                    "starlingx-26.09.5"],
#    "release_files": {"starlingx-26.09.3": ["starlingx-26.09.3.iso",
#                                            "starlingx-26.09.3.sig"],
#                      "starlingx-26.09.4": ["starlingx-26.09.4.patch"],
#                      "starlingx-26.09.5": ["starlingx-26.09.5.patch"]},
#    "iso_release_id": "starlingx-26.09.3"}
#
# Example 2, for_sw_deploy_mp with the same vault. The subcloud has the
# prepatched 26.09.3 deployed and the patch 26.09.4 available (already
# uploaded). The override etcd-3.5.26_26.09.5 comes from release 26.09.5, so
# only that patch is sent:
#   select_prestage_files.py --prestage-reason for_sw_deploy_mp \
#       --release-id starlingx-26.09.3 \
#       --metapackage-overrides etcd-3.5.26_26.09.5 \
#       --sc "starlingx-26.09.0:deployed,starlingx-26.09.3:deployed,\
#             starlingx-26.09.5:deployed" \
#       --sub "starlingx-26.09.3:deployed:iso,\
#              starlingx-26.09.4:available:patch"
#   {"files": ["starlingx-26.09.5.patch"],
#    "release_ids": ["starlingx-26.09.5"],
#    "release_files": {"starlingx-26.09.5": ["starlingx-26.09.5.patch"]},
#    "iso_release_id": null}
#
# Example 3, an error. Same inputs as example 2, but the override
# etcd-3.5.26_26.09.6 comes from release 26.09.6, which is not in the vault:
#   {"error": "Release 26.09.6 (metapackage etcd-3.5.26_26.09.6) is not in the
#    dc-vault."}

import glob
import json
import os
import re
import sys
import traceback
from argparse import ArgumentParser

FOR_SW_DEPLOY = "for_sw_deploy"
FOR_SW_DEPLOY_MP = "for_sw_deploy_mp"
DC_VAULT_SOFTWARE_DIR = "/opt/dc-vault/software"
# Index written by 'dcmanager software upload' in each MM.mm directory.
INDEX_FILENAME = "index-filename-to-relid.txt"
_SC_DEPLOYED = {"deployed"}
_SUB_DEPLOYED = {"deployed", "deployed-partial", "unavailable"}
_SUB_AVAILABLE = {"available"}
_VERSION_RE = re.compile(r"(?:^|[-_])(\d+\.\d+\.\d+)$")


class PrestageError(Exception):
    """The files to prestage cannot be selected; the message has the reason."""


def _log(msg):
    # stdout is reserved for the JSON result.
    print("select_prestage_files: %s" % msg, file=sys.stderr)


def _version_key(version):
    """'26.10.10' -> (26, 10, 10), so 26.10.10 sorts after 26.10.2."""
    return tuple(int(p) for p in version.split("."))


def _version_of(name):
    """Return the release version (MM.mm.ppp) at the end of an id.

    The id is a release (starlingx-26.10.2) or a metapackage
    (etcd-3.5.26_26.10.0). The version follows the last '-' or '_', or is the
    whole name. Return None if the name does not end with a version.

    'starlingx-26.10.2'          -> '26.10.2'
    'starlingx-26.09.100'        -> '26.09.100'
    'etcd-3.5.26_26.10.0'        -> '26.10.0' (not the etcd version 3.5.26)
    'k8s-1.34.8-kubelet_26.10.1' -> '26.10.1'
    '26.10.2'                    -> '26.10.2'
    'starlingx-26.10'            -> None
    'etcd-3.5.26'                -> '3.5.26' (the id of a metapackage always
                                    ends with its release, so this is not
                                    expected)
    """
    match = _VERSION_RE.search(name or "")
    return match.group(1) if match else None


def _major_of(version):
    """'26.09.1' -> '26.09'"""
    return version.rsplit(".", 1)[0]


def parse_records(text):
    """Parse '<release>:<state>[:<kind>]' records to {release: (state, kind)}.

    kind is 'iso' (a GA or prepatched ISO release) or 'patch', as found by the
    role with 'software show' on the subcloud. It is None if the record has no
    kind.
    """
    records = {}
    for item in (text or "").replace(",", "\n").splitlines():
        release, _, rest = item.strip().partition(":")
        state, _, kind = rest.partition(":")
        if release and state:
            records[release.strip()] = (
                state.strip().lower(),
                kind.strip().lower() or None,
            )
    return records


def _versions(records, states, major=None, kind=None):
    """Return the versions of the records whose state is in states.

    If given, only the records of that kind and of that major (MM.mm) are kept.
    """
    versions = [
        _version_of(release)
        for release, (state, k) in records.items()
        if state in states and (kind is None or k == kind)
    ]
    return [v for v in versions if v and (major is None or _major_of(v) == major)]


def _top(records, states, major=None):
    """Return the highest version of the records in states, or None if none."""
    versions = _versions(records, states, major)
    return max(versions, key=_version_key) if versions else None


def _read_index(vault_dir):
    """Read the vault's index into the release info of each file.

    This is the only function that knows the format of the index. Return
    {file: info}, where info has the keys that USM's
    get_release_info().to_dict() had: file, type (iso or patch), release_id,
    sw_version and prepatched_iso (None for a patch).

    Written by 'dcmanager software upload': one line per .iso or .patch
    file, with 6 fields separated by whitespace, and # for comments:
        # file  release_id  sw_version  type  sig  reboot_required
        starlingx-27.03.1.patch  starlingx-27.03.1  27.03.1  patch  -  N
        starlingx-27.03.2.iso  starlingx-27.03.2  27.03.2  prepatched-iso  <sig>  Y
    type is ga-iso, prepatched-iso or patch. The sig and reboot_required
    fields are not used.
    """
    path = os.path.join(vault_dir, INDEX_FILENAME)
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise PrestageError("Cannot read the dc-vault index %s: %s" % (path, e))
    index = {}
    for line in lines:
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if len(fields) != 6:
            raise PrestageError(
                "Bad line in the dc-vault index %s (expected file release_id "
                "sw_version type sig reboot_required): %s" % (path, line)
            )
        name, release_id, sw_version, index_type = fields[:4]
        index[name] = {
            "file": name,
            "type": {"ga-iso": "iso", "prepatched-iso": "iso"}.get(
                index_type, index_type
            ),
            "release_id": release_id,
            "sw_version": sw_version,
            "prepatched_iso": (
                None if index_type == "patch" else index_type == "prepatched-iso"
            ),
        }
    return index


def load_releases(vault_dir, major):
    """Return the release of each .iso and .patch file in vault_dir.

    Return [{"version", "release", "files", "type"}], sorted by version. The
    release of each file comes from the dc-vault index (see _read_index); a
    file that is not in the index is skipped, with a warning. Raise
    PrestageError if the directory is missing or has no file in the index, if
    the release info of a file is not usable or not of the major (MM.mm), or
    if an ISO has no .sig of the same base name.
    """
    if not os.path.isdir(vault_dir):
        raise PrestageError("The dc-vault directory %s does not exist." % vault_dir)
    index = _read_index(vault_dir)
    paths = glob.glob(os.path.join(vault_dir, "*.iso"))
    paths += glob.glob(os.path.join(vault_dir, "*.patch"))
    if not paths:
        raise PrestageError("No .iso or .patch file in the dc-vault %s." % vault_dir)
    rows = []
    for path in sorted(paths):
        name = os.path.basename(path)
        info = index.get(name)
        if info is None:
            _log("skipping %s: not in the dc-vault index" % name)
            continue
        try:
            file_type = info["type"]
            row = {
                "version": info["sw_version"],
                "release": info["release_id"],
                "files": [name],
                "type": file_type,
            }
        except KeyError as e:
            raise PrestageError("Release info of %s has no %s." % (name, e))
        if file_type not in ("iso", "patch") or not _version_of(row["release"]):
            raise PrestageError(
                "Unexpected release info of %s: type %s, release %s."
                % (name, file_type, row["release"])
            )
        if _major_of(row["version"]) != major:
            raise PrestageError(
                "%s is release %s, not of the major %s of the dc-vault %s."
                % (name, row["version"], major, vault_dir)
            )
        if file_type == "iso":
            sig = os.path.splitext(name)[0] + ".sig"
            if not os.path.isfile(os.path.join(vault_dir, sig)):
                raise PrestageError("%s has no %s in %s." % (name, sig, vault_dir))
            row["files"].append(sig)
        rows.append(row)
    if not rows:
        raise PrestageError(
            "No .iso or .patch file of the dc-vault index in %s." % vault_dir
        )
    return sorted(rows, key=lambda r: _version_key(r["version"]))


def check_system_controller(major, sc_records):
    """Fail if the major (MM.mm) to prestage is above the system controller's.

    The major of the system controller is that of its highest deployed
    release (26.10.2 -> 26.10).
    """
    sc_top = _top(parse_records(sc_records), _SC_DEPLOYED)
    if not sc_top:
        raise PrestageError("No deployed release on the system controller.")
    sc_major = _major_of(sc_top)
    if _version_key(major) > _version_key(sc_major):
        raise PrestageError(
            "Major %s is above the major %s of the release deployed on the "
            "system controller (%s)." % (major, sc_major, sc_top)
        )
    _log("system controller deployed release %s, major %s" % (sc_top, sc_major))


def select(rows, sub, major, limit=None):
    """Return the release rows to prestage, in version order.

    rows are the releases of the dc-vault of the major (MM.mm). sub is
    {release: (state, kind)} of the subcloud (see parse_records). The
    subcloud has the major if it has a deployed,
    deployed-partial or unavailable release of it, or an available ISO
    release (the GA release or a prepatched one). An available patch alone
    does not make the major.

    A subcloud has one ISO per major: a subcloud with the major never gets
    another ISO of it.

    - Without the major: select the highest ISO (GA or prepatched) and the
      patches above it.
    - With the major: select only the patches above its highest deployed,
      deployed-partial or unavailable release (above its available ISO
      release if none is deployed), and no ISO.

    Releases that are available on the subcloud are not selected again. limit
    is a release version (MM.mm.ppp): nothing above it is selected.

    Raise PrestageError if the kind of an available release of the major is
    unknown, or if an ISO is needed and there is none.
    """
    deployed = _versions(sub, _SUB_DEPLOYED, major)
    sub_available = set(_versions(sub, _SUB_AVAILABLE, major))
    sub_isos = _versions(sub, _SUB_AVAILABLE, major, "iso")
    sub_patches = _versions(sub, _SUB_AVAILABLE, major, "patch")
    if len(sub_isos) + len(sub_patches) != len(sub_available):
        raise PrestageError(
            "Cannot tell if the available releases %s on the subcloud are ISOs "
            "or patches (no kind in --sub)."
            % ", ".join(sorted(sub_available - set(sub_isos) - set(sub_patches)))
        )

    if limit:
        rows = [r for r in rows if _version_key(r["version"]) <= _version_key(limit)]
    patches = [r for r in rows if r["type"] == "patch"]

    if deployed or sub_isos:
        top = max(deployed or sub_isos, key=_version_key)
        _log("subcloud has the major, threshold %s; sending patches above it" % top)
        picked = [p for p in patches if _version_key(p["version"]) > _version_key(top)]
    else:
        # The subcloud has no release of the major: it needs a GA or prepatched
        # ISO (its .sig is checked when the vault is read).
        isos = [r for r in rows if r["type"] == "iso"]
        if not isos:
            raise PrestageError(
                "The subcloud has no release of the major and the dc-vault has no "
                "GA or prepatched ISO%s." % (" at or below %s" % limit if limit else "")
            )
        # The highest ISO release (at or below the limit) has the most releases.
        iso = max(isos, key=lambda r: _version_key(r["version"]))
        _log("subcloud has no release of the major; sending ISO %s" % iso["release"])
        picked = [iso] + [
            p
            for p in patches
            if _version_key(p["version"]) > _version_key(iso["version"])
        ]
    return [r for r in picked if r["version"] not in sub_available]


def _check_release(version, rows, picked, sub_top, sub_available):
    """Return None if the release will be on the subcloud after the upload.

    Otherwise, return the reason why it will not. A release will be there if
    the subcloud already has it (it is in sub_available, the releases uploaded
    but not deployed, as an ISO uploaded before a major upgrade) or a higher
    one (sub_top is its highest deployed release), or if it is sent. The dc-vault
    has one ISO per major, so an ISO that is sent is the release itself.
    """
    key = _version_key(version)
    if version in sub_available:
        return None
    if sub_top and key <= _version_key(sub_top):
        return None
    # In the vault: a file of that release, or an ISO that contains it.
    if not any(
        r["version"] == version
        or (r["type"] == "iso" and key <= _version_key(r["version"]))
        for r in rows
    ):
        return "is not in the dc-vault"
    if any(r["version"] == version for r in picked):
        return None
    return (
        "is in the dc-vault but would not be prestaged to this subcloud: it is "
        "only in a prepatched ISO and the subcloud already has the major"
    )


def _required_releases(release_id, overrides):
    """Return {version: why} for the releases the subcloud needs.

    Raise PrestageError for an id with no release version, and for an override
    that is not of the major of release_id or not above release_id (a
    release-id MM.mm.x only accepts overrides from MM.mm.y, with y greater
    than x).
    """
    base = _version_of(release_id)
    if not base:
        raise PrestageError("Cannot get the release version of %s." % release_id)
    required = {base: "--release-id %s" % release_id}
    for mp_id in overrides:
        version = _version_of(mp_id)
        if not version:
            raise PrestageError(
                "Cannot get the release version of metapackage %s." % mp_id
            )
        if _major_of(version) != _major_of(base):
            raise PrestageError(
                "Metapackage %s (release %s) is not of the major of --release-id %s."
                % (mp_id, version, release_id)
            )
        if _version_key(version) <= _version_key(base):
            raise PrestageError(
                "Metapackage %s (release %s) must be of a release above --release-id %s."
                % (mp_id, version, release_id)
            )
        required.setdefault(version, "metapackage %s" % mp_id)
    return required


def _check_pre_upgrade_deploy_release(version, rows):
    """Raise PrestageError unless version is a major or prepatched release.

    With --pre-upgrade-deploy, --release-id must be a .0 release or a release
    that has an ISO in the vault (a prepatched ISO), not a patch.
    """
    if version.endswith(".0") or any(
        r["type"] == "iso" and r["version"] == version for r in rows
    ):
        return
    raise PrestageError(
        "--release-id %s must be a major release or a prepatched release, "
        "with --pre-upgrade-deploy." % version
    )


def _check_patching_only(release_id, sub, major):
    """Raise PrestageError unless the subcloud can be patched to release_id.

    --metapackage-overrides only applies to patching: the subcloud must run
    the major (a deployed release of it), and must not have been deployed with
    a prepatched ISO above release_id. A prepatched ISO or a major upgrade is
    prestaged with for_sw_deploy.
    """
    if not _versions(sub, _SUB_DEPLOYED, major):
        raise PrestageError(
            "--metapackage-overrides only applies to patching: the subcloud has "
            "no deployed release of %s. Use for_sw_deploy for a major upgrade "
            "or a prepatched ISO." % major
        )
    base = _version_of(release_id)
    above = [
        v
        for v in _versions(sub, _SUB_DEPLOYED, major, "iso")
        if _version_key(v) > _version_key(base)
    ]
    if above:
        raise PrestageError(
            "--metapackage-overrides only applies to patching: the subcloud was "
            "deployed with the prepatched ISO release %s, above --release-id %s. "
            "Use for_sw_deploy for a prepatched ISO."
            % (max(above, key=_version_key), release_id)
        )


def run(args):
    # --release is the major (MM.mm) for for_sw_deploy. --release-id is the
    # product release (<name>-MM.mm.ppp, for example starlingx-26.10.2) for
    # for_sw_deploy_mp. --metapackage-overrides and --pre-upgrade-deploy only
    # apply to for_sw_deploy_mp.
    required = {}
    limit = None
    overrides = []
    release_id = args.release_id
    if args.prestage_reason == FOR_SW_DEPLOY_MP:
        if not release_id:
            raise PrestageError("for_sw_deploy_mp requires --release-id.")
        overrides = args.metapackage_overrides or []
        if bool(overrides) == bool(args.pre_upgrade_deploy):
            raise PrestageError(
                "for_sw_deploy_mp requires exactly one of --metapackage-overrides "
                "and --pre-upgrade-deploy."
            )
        required = _required_releases(release_id, overrides)
        # The pre-upgrade-deploy metapackages are in the release itself. The
        # overrides are in newer releases: send up to the highest of them.
        limit = _version_of(release_id)
        if overrides:
            limit = max(required, key=_version_key)
        major = _major_of(_version_of(release_id))
    else:
        if not args.release:
            raise PrestageError("--release (the major MM.mm) is required.")
        if not re.fullmatch(r"\d+\.\d+", args.release):
            raise PrestageError("--release %s is not a major MM.mm." % args.release)
        major = args.release

    vault_rows = load_releases(os.path.join(args.vault_dir, major), major)
    check_system_controller(major, args.sc)
    if args.pre_upgrade_deploy and args.prestage_reason == FOR_SW_DEPLOY_MP:
        _check_pre_upgrade_deploy_release(_version_of(release_id), vault_rows)
    sub = parse_records(args.sub)
    if overrides:
        _check_patching_only(release_id, sub, major)
    picked = select(vault_rows, sub, major, limit)
    for version in sorted(required, key=_version_key):
        reason = _check_release(
            version,
            vault_rows,
            picked,
            _top(sub, _SUB_DEPLOYED, major),
            set(_versions(sub, _SUB_AVAILABLE, major)),
        )
        if reason:
            raise PrestageError(
                "Release %s (%s) %s." % (version, required[version], reason)
            )
    files = [f for r in picked for f in r["files"]]
    _log("files to transfer: %s" % (", ".join(files) or "(none)"))
    # The dc-vault has one .patch per release, and an ISO is never sent with
    # the .patch of its release: each selected row is a release of its own.
    release_ids = [r["release"] for r in picked]
    release_files = {r["release"]: r["files"] for r in picked}
    # The release of the ISO sent, if any: the role builds its pre-upgrade-deploy
    # commit for for_sw_deploy.
    iso_release_id = next((r["release"] for r in picked if r["type"] == "iso"), None)
    return {
        "files": files,
        "release_ids": release_ids,
        "release_files": release_files,
        "iso_release_id": iso_release_id,
    }


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prestage-reason",
        default=FOR_SW_DEPLOY,
        choices=[FOR_SW_DEPLOY, FOR_SW_DEPLOY_MP],
    )
    parser.add_argument("--release")
    parser.add_argument("--release-id")
    parser.add_argument("--metapackage-overrides", nargs="+")
    parser.add_argument("--pre-upgrade-deploy", action="store_true")
    parser.add_argument("--sc", default="")
    parser.add_argument("--sub", default="")
    parser.add_argument("--vault-dir", default=DC_VAULT_SOFTWARE_DIR)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except PrestageError as e:
        return {"error": str(e)}
    except Exception as e:  # report any other failure, do not skip it
        _log(traceback.format_exc())
        return {"error": "Unexpected %s: %s" % (type(e).__name__, e)}


if __name__ == "__main__":
    print(json.dumps(main()))
