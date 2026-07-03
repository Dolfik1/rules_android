# pylint: disable=g-direct-third-party-import
# Copyright 2026 The Bazel Authors. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Shared library for extracting proguard spec files from JARs and AARs.

This reimplements AGP's per-archive shrinker-rule selection. The key facts it
models (see AGP's ``EmbeddedRulesExtractor`` and ``GradleVersion``):

  * Rules live either under legacy ``META-INF/proguard/`` or under
    ``META-INF/com.android.tools/<config-dir>/``.
  * Within a SINGLE archive, if the ``META-INF/com.android.tools/`` directory
    exists at all, the legacy ``META-INF/proguard/`` rules of that same archive
    are ignored entirely -- even if no config dir ends up matching.
  * A config dir is selected only when its name matches the R8 version-range
    grammar ``r8(-from-X)?(-upto-Y)?`` and the running R8 version falls in range
    (``from`` inclusive, ``upto`` exclusive). ``META-INF/com.android.tools/
    proguard/`` therefore never matches.
  * Version comparison is prerelease-aware: ``1.5.0-alpha`` sorts below
    ``1.5.0``.

Selection is applied INDEPENDENTLY to each input archive; merging archives
before selection (as the deploy jar does) destroys the per-archive provenance
this algorithm relies on, which is why callers must pass per-library jars.
"""

from __future__ import absolute_import
from __future__ import division
from __future__ import print_function

import io
import re
import zipfile

# Rule locations. Prefix matching is case-insensitive to mirror AGP, which
# lowercases entry paths before matching.
_LEGACY_PREFIX = "META-INF/proguard/"
_TOOLS_PREFIX = "META-INF/com.android.tools/"

# Grammar for a config directory name directly under META-INF/com.android.tools/.
# Bounds deliberately exclude ':' and '@' (maven-coordinate separators). Matched
# against the lowercased name with a full match, so "proguard" and other
# non-R8 names never match.
_CONFIG_DIR_RE = re.compile(r"r8(?:-from-([^:@]+?))?(?:-upto-([^:@]+?))?")

# Verdicts recorded in the selection manifest.
SELECTED = "SELECTED"
SUPPRESSED_BY_TOOLS_DIR = "SUPPRESSED_BY_TOOLS_DIR"
VERSION_EXCLUDED = "VERSION_EXCLUDED"
NON_R8_DIR = "NON_R8_DIR"
MALFORMED = "MALFORMED"


def _parse_version(text):
  """Parse a dotted version into a comparable form.

  Args:
    text: e.g. "9.1.31" or "1.5.0-alpha01".

  Returns:
    A (numbers_tuple, prerelease_str) pair, or None if the numeric part is not
    a dot-separated run of integers. An empty prerelease_str denotes a release.
  """
  base, _, prerelease = text.strip().partition("-")
  parts = base.split(".")
  numbers = []
  for part in parts:
    if not part.isdigit():
      return None
    numbers.append(int(part))
  return (tuple(numbers), prerelease)


def _cmp_versions(a, b):
  """Compare two parsed versions AGP-style. Returns -1, 0 or 1 (a vs b)."""
  a_nums, a_pre = a
  b_nums, b_pre = b
  width = max(len(a_nums), len(b_nums))
  a_nums = a_nums + (0,) * (width - len(a_nums))
  b_nums = b_nums + (0,) * (width - len(b_nums))
  if a_nums != b_nums:
    return -1 if a_nums < b_nums else 1
  # Same numbers: a release outranks a prerelease of the same numbers.
  if a_pre == b_pre:
    return 0
  if a_pre == "":
    return 1
  if b_pre == "":
    return -1
  # Both prereleases: lexical comparison is a pragmatic stand-in for AGP's
  # richer preview ordering; adequate for gating on real R8 config dirs.
  return -1 if a_pre < b_pre else 1


def _classify_config_dir(name, r8_version):
  """Classify an immediate config-dir name against the running R8 version.

  Args:
    name: the directory name directly under META-INF/com.android.tools/.
    r8_version: the parsed running R8 version.

  Returns:
    SELECTED, VERSION_EXCLUDED or NON_R8_DIR.
  """
  match = _CONFIG_DIR_RE.fullmatch(name.lower())
  if not match:
    return NON_R8_DIR
  from_bound, upto_bound = match.group(1), match.group(2)
  if from_bound is not None:
    parsed = _parse_version(from_bound)
    # from is INCLUSIVE: exclude iff from > version. An unparseable bound is
    # treated as "cannot satisfy", so the dir is excluded.
    if parsed is None or _cmp_versions(parsed, r8_version) > 0:
      return VERSION_EXCLUDED
  if upto_bound is not None:
    parsed = _parse_version(upto_bound)
    # upto is EXCLUSIVE: exclude iff upto <= version.
    if parsed is None or _cmp_versions(parsed, r8_version) <= 0:
      return VERSION_EXCLUDED
  return SELECTED


def _under(entry, prefix):
  return entry.lower().startswith(prefix.lower())


def ClassifyJarEntries(namelist, r8_version, consider_legacy=True):
  """Classify every embedded rule entry in a single archive.

  Args:
    namelist: the archive's entry names (zipfile.ZipFile.namelist()).
    r8_version: the parsed running R8 version (from _parse_version).
    consider_legacy: whether legacy META-INF/proguard/ rules may be selected.
      False for AAR classes.jars, where AGP never reads legacy rules.

  Returns:
    A list of (entry_path, verdict) for regular files under a rule location,
    sorted by entry path. Directory entries are omitted.
  """
  tools_dir_exists = any(_under(e, _TOOLS_PREFIX) for e in namelist)
  results = []
  for entry in sorted(namelist):
    if entry.endswith("/"):
      continue  # directory marker, never a rule
    if _under(entry, _TOOLS_PREFIX):
      rest = entry[len(_TOOLS_PREFIX):]
      segments = rest.split("/")
      # Only files directly inside a single config dir are candidates
      # (non-recursive): META-INF/com.android.tools/<D>/<file>.
      if len(segments) == 2 and segments[1]:
        results.append((entry, _classify_config_dir(segments[0], r8_version)))
      else:
        results.append((entry, MALFORMED))
    elif _under(entry, _LEGACY_PREFIX):
      rest = entry[len(_LEGACY_PREFIX):]
      if not rest or "/" in rest:
        continue  # only immediate files are legacy rules
      if consider_legacy and not tools_dir_exists:
        results.append((entry, SELECTED))
      else:
        results.append((entry, SUPPRESSED_BY_TOOLS_DIR))
  return results


def SelectAndEmitFromJars(jar_paths, r8_version, output, manifest):
  """Run per-jar selection over many jars, emitting rules and a manifest.

  Args:
    jar_paths: iterable of paths to input JARs.
    r8_version: the R8 version string used for gating (e.g. "9.1.31").
    output: binary file object for the merged, selected .pro output.
    manifest: text file object for the selection manifest.
  """
  parsed_version = _parse_version(r8_version)
  if parsed_version is None:
    raise ValueError("Unparseable --r8_version: %r" % r8_version)

  manifest.write("# r8_version: %s\n" % r8_version)
  selected = []  # (jar_path, entry, content_bytes)
  manifest_rows = []  # (jar_path, entry, verdict)
  for jar_path in sorted(jar_paths):
    with zipfile.ZipFile(jar_path, "r") as jar:
      verdicts = ClassifyJarEntries(jar.namelist(), parsed_version)
      for entry, verdict in verdicts:
        manifest_rows.append((jar_path, entry, verdict))
        if verdict == SELECTED:
          selected.append((jar_path, entry, jar.read(entry)))

  for jar_path, entry, content in sorted(selected, key=lambda r: (r[0], r[1])):
    output.write(("# %s!%s\n" % (jar_path, entry)).encode("utf-8"))
    output.write(content)
    if not content.endswith(b"\n"):
      output.write(b"\n")

  for jar_path, entry, verdict in sorted(manifest_rows):
    manifest.write("%s\t%s\t%s\n" % (verdict, jar_path, entry))


def ExtractEmbeddedProguardFromAar(aar, output, r8_version):
  """Select embedded rules from an AAR (AGP semantics).

  Within the AAR's classes.jar, config dirs under META-INF/com.android.tools/
  are version-gated; legacy META-INF/proguard/ inside classes.jar is never
  read. If classes.jar contains ANY com.android.tools entries, the top-level
  proguard.txt is suppressed (its mere existence decides, not what it yields);
  otherwise proguard.txt is emitted if present.

  Args:
    aar: the AAR (zipfile.ZipFile) to extract from.
    output: binary file object to write to.
    r8_version: the R8 version string used for gating.
  """
  parsed_version = _parse_version(r8_version)
  if parsed_version is None:
    raise ValueError("Unparseable --r8_version: %r" % r8_version)

  classes_jar = "classes.jar"
  proguard_spec = "proguard.txt"

  tools_dir_exists = False
  if classes_jar in aar.namelist():
    with zipfile.ZipFile(io.BytesIO(aar.read(classes_jar)), "r") as jar:
      names = jar.namelist()
      tools_dir_exists = any(_under(e, _TOOLS_PREFIX) for e in names)
      verdicts = ClassifyJarEntries(names, parsed_version, consider_legacy=False)
      for entry, verdict in verdicts:
        if verdict == SELECTED:
          output.write(b"\n")
          output.write(jar.read(entry))

  if not tools_dir_exists and proguard_spec in aar.namelist():
    output.write(aar.read(proguard_spec))


def ExtractEmbeddedProguardFromAarLegacy(aar, output):
  """Extract only the top-level proguard.txt from an AAR (pre-R8 behavior)."""
  proguard_spec = "proguard.txt"
  if proguard_spec in aar.namelist():
    output.write(aar.read(proguard_spec))


def StripEmbeddedRules(input_jar, output_jar):
  """Copy a JAR, dropping all embedded shrinker-rule entries.

  Removes every entry (files and directory markers) under META-INF/proguard/
  and META-INF/com.android.tools/. Output is deterministic: entries are written
  sorted by name with a fixed timestamp, preserving each entry's compression.

  Args:
    input_jar: path to the source JAR (left untouched).
    output_jar: path to write the stripped JAR to.
  """
  with zipfile.ZipFile(input_jar, "r") as zin:
    with zipfile.ZipFile(output_jar, "w") as zout:
      for info in sorted(zin.infolist(), key=lambda i: i.filename):
        name = info.filename
        if _under(name, _LEGACY_PREFIX) or _under(name, _TOOLS_PREFIX):
          continue
        out_info = zipfile.ZipInfo(name)  # fixed 1980-01-01 timestamp
        out_info.compress_type = info.compress_type
        out_info.external_attr = info.external_attr
        out_info.internal_attr = info.internal_attr
        zout.writestr(out_info, zin.read(name))
