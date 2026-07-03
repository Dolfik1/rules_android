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
"""A tool for selecting embedded proguard/R8 rules across many JARs.

Two modes:

  * Extraction (default): given a params file listing per-library JARs and the
    running R8 version, apply AGP's per-archive rule selection and write a
    merged .pro plus a selection manifest.
  * Strip (--strip_jar/--strip_output): copy a JAR with all embedded rule
    entries (META-INF/proguard/, META-INF/com.android.tools/) removed, so it
    can be handed to R8 without R8's own (per-merged-archive, incorrect)
    extractor firing.

Windows MAX_PATH junction handling is intentionally not applied to the
multi-JAR extraction path (the JAR set arrives via a params file of exec
paths); it is retained only where a single path is handled.
"""

from __future__ import absolute_import
from __future__ import division
from __future__ import print_function

# Do not edit this line. Copybara replaces it with PY2 migration helper.
from absl import app
from absl import flags

from tools.android import json_worker_wrapper
from tools.android import proguard_extractor_lib

FLAGS = flags.FLAGS

flags.DEFINE_string(
    "input_jars_params",
    None,
    "Params file listing input JARs to select rules from, one path per line.",
)
flags.DEFINE_string(
    "output_proguard_file", None, "Output file for the selected proguard rules."
)
flags.DEFINE_string(
    "output_manifest", None, "Output file for the selection manifest."
)
flags.DEFINE_string(
    "r8_version", None, "Running R8 version used to gate config directories."
)
flags.DEFINE_string(
    "strip_jar", None, "Strip mode: JAR to copy with embedded rules removed."
)
flags.DEFINE_string(
    "strip_output", None, "Strip mode: output path for the stripped JAR."
)


def _ReadJarList(params_path):
  with open(params_path, "r") as f:
    return [line.strip() for line in f if line.strip()]


def _ExtractMain(input_jars_params, r8_version, output_proguard_file,
                 output_manifest):
  jar_paths = _ReadJarList(input_jars_params)
  with open(output_proguard_file, "wb") as output:
    with open(output_manifest, "w") as manifest:
      proguard_extractor_lib.SelectAndEmitFromJars(
          jar_paths, r8_version, output, manifest
      )


def _StripMain(strip_jar, strip_output):
  proguard_extractor_lib.StripEmbeddedRules(strip_jar, strip_output)


def main(unused_argv):
  if FLAGS.strip_jar:
    if not FLAGS.strip_output:
      raise app.UsageError("--strip_output is required with --strip_jar")
    _StripMain(FLAGS.strip_jar, FLAGS.strip_output)
    return

  for required in ("input_jars_params", "r8_version", "output_proguard_file",
                   "output_manifest"):
    if not getattr(FLAGS, required):
      raise app.UsageError("--%s is required in extraction mode" % required)
  _ExtractMain(
      FLAGS.input_jars_params,
      FLAGS.r8_version,
      FLAGS.output_proguard_file,
      FLAGS.output_manifest,
  )


if __name__ == "__main__":
  json_worker_wrapper.wrap_worker(FLAGS, main, app.run)
