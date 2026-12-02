"""Tests for generated local input-manifest tooling."""

from __future__ import annotations

import importlib.util
import os
import re
import select
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from ntuple_wizard_core import (
    BUNDLE_ROOT_NAME,
    WizardState,
    build_condor,
    build_python,
    build_readme,
    build_slurm,
    render_bundle_template,
    write_bundle,
)
from build_site import TEMPLATE_IDS, build_site, render_wizard_html, runtime_text
from wizard_text import catalog, parse_catalog, wizard_text


_RENDERED = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_RENDERED.cleanup)


def rendered_script(name: str) -> Path:
    """Return a script from templates/ filled in the way the wizards fill it in."""
    target = Path(_RENDERED.name) / name
    if not target.exists():
        target.write_text(render_bundle_template(name))
    return target


class WizardPageTest(unittest.TestCase):
    ATLAS_DIR = Path(__file__).parent

    def test_script_and_stylesheet_urls_carry_a_content_hash(self) -> None:
        import hashlib

        page = render_wizard_html()
        for name in ("ntuple-wizard.js", "ntuple-wizard.css"):
            digest = hashlib.sha256((self.ATLAS_DIR / name).read_bytes()).hexdigest()[:10]
            self.assertIn(f"{name}?v={digest}", page)

    def test_page_keys_all_exist_in_the_catalog(self) -> None:
        source = (self.ATLAS_DIR / "ntuple-wizard.html.j2").read_text()
        used = set(re.findall(r"\bt\('([a-z0-9.-]+)'", source))
        self.assertTrue(used)
        self.assertEqual(sorted(used - set(catalog())), [])

    def test_rendered_page_is_complete_and_makes_no_requests(self) -> None:
        html = render_wizard_html()
        outside_scripts = re.sub(r"<script.*?</script>", "", html, flags=re.S)
        self.assertNotIn("{{", outside_scripts)
        self.assertIn("SLURM on NERSC Perlmutter</option>", html)
        for name in TEMPLATE_IDS:
            self.assertIn(f'id="template-{name}"', html)
        for element_id in ("object-config", "wizard-text"):
            self.assertIn(f'id="{element_id}"', html)
        script = (self.ATLAS_DIR / "ntuple-wizard.js").read_text()
        self.assertNotIn("fetch(", script)

    def test_only_runtime_entries_reach_the_browser(self) -> None:
        html = render_wizard_html()
        self.assertIn("bundle.section-slurm", html)
        self.assertNotIn("field.qos-label", re.search(r'id="wizard-text">(.*?)</script>', html, re.S).group(1))

    def test_every_key_the_script_uses_is_in_the_catalog_and_embedded(self) -> None:
        script = (self.ATLAS_DIR / "ntuple-wizard.js").read_text()
        keys = set(re.findall(r'wizard(?:Text|Html)\(\s*"([^"]+)"', script))
        keys |= set(re.findall(r'"([a-z]+\.[a-z0-9-]+)"', script))
        keys -= {"ntuple-wizard.objects.json"}
        plural_bases = set(re.findall(r'pluralKey\(\s*"([^"]+)"', script))
        for base in plural_bases:
            keys.discard(base)
            keys |= {f"{base}-one", f"{base}-many"}
        self.assertTrue(keys)
        embedded = runtime_text()
        for key in sorted(keys):
            with self.subTest(key=key):
                self.assertIn(key, catalog())
                self.assertIn(key, embedded)

    def test_every_key_the_python_programs_use_is_in_the_catalog(self) -> None:
        prefixes = {key.split(".")[0] for key in catalog()}
        pattern = re.compile(r'"((?:%s)\.[a-z0-9.-]+)"' % "|".join(sorted(prefixes)))
        for name in ("ntuple-wizard-tui.py", "ntuple_wizard_core.py"):
            source = (self.ATLAS_DIR / name).read_text()
            plural_bases = set(re.findall(r'plural_text\(\s*"([^"]+)"', source))
            used = set(pattern.findall(source)) - plural_bases
            for base in plural_bases:
                used |= {f"{base}-one", f"{base}-many"}
            for key in sorted(used):
                with self.subTest(file=name, key=key):
                    self.assertIn(key, catalog())

    def test_every_catalog_reference_in_the_templates_exists_and_reaches_the_browser(self) -> None:
        embedded = runtime_text()
        for template in sorted((self.ATLAS_DIR / "templates").iterdir()):
            source = template.read_text()
            keys = set(re.findall(r"{{@([a-z0-9.-]+)}}", source))
            keys |= set(re.findall(r'message\(\s*"([a-z]+\.[a-z0-9.-]+)"', source))
            for prefix in re.findall(r"{{MESSAGES:([a-z]+)}}", source):
                keys |= {key for key in catalog() if key.startswith(f"{prefix}.")}
            for key in sorted(keys):
                with self.subTest(template=template.name, key=key):
                    self.assertIn(key, catalog())
                    self.assertIn(key, embedded)

    def test_rendered_bundle_scripts_have_no_placeholders_left(self) -> None:
        for name in ("make-manifest.template.py", "run-pcdf.template.py", "run-pcdf.template.sh",
                     "run-pcdf-condor-job.template.sh"):
            with self.subTest(template=name):
                text = render_bundle_template(name)
                self.assertNotRegex(text, r"{{@|{{MESSAGES:")

    def test_keyboard_hint_matches_the_shortcuts_the_script_handles(self) -> None:
        html = render_wizard_html()
        hint = re.search(r'<p class="keyboard-help.*?</p>', html, re.S).group(0)
        self.assertEqual(re.findall(r"<kbd[^>]*>([^<]+)</kbd>", hint), ["F8", "F9", "F1"])
        self.assertEqual(re.findall(r'data-mac="([^"]+)"', hint), ["Shift+Enter", "Enter", "\u2318/"])
        self.assertEqual(set(re.findall(r'aria-keyshortcuts="([^"]+)"', html)), {"F8", "F9", "F1"})
        script = (self.ATLAS_DIR / "ntuple-wizard.js").read_text()
        for marker in ('event.key === "F1"', 'event.key === "F8"', 'event.key === "F9"',
                       'event.key === "Enter"', 'event.key === "/"', "event.metaKey"):
            self.assertIn(marker, script)

    def test_catalog_rejects_duplicate_and_malformed_keys(self) -> None:
        with self.assertRaises(ValueError):
            parse_catalog("@@ a\none\n@@ a\ntwo\n")
        with self.assertRaises(ValueError):
            parse_catalog('@@ key" and runs to the next one\nbody\n')

    def test_build_writes_a_site_that_links_only_local_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            build_site(Path(temporary))
            names = {path.name for path in Path(temporary).iterdir()}
            self.assertEqual(names, {"index.html", "ntuple-wizard.css", "ntuple-wizard.js", "assets"})
            page = (Path(temporary) / "index.html").read_text()
            self.assertRegex(page, r'href="ntuple-wizard\.css\?v=[0-9a-f]{10}"')
            self.assertRegex(page, r'src="ntuple-wizard\.js\?v=[0-9a-f]{10}"')


class ManifestPromptTest(unittest.TestCase):
    def test_prompt_is_passed_to_input_with_its_color_codes_marked_invisible(self) -> None:
        from rich.console import Console
        from rich.text import Text

        helper = rendered_script("make-manifest.template.py")
        spec = importlib.util.spec_from_file_location("make_manifest_for_test", helper)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        prompt = Text.assemble("Directory ", ("(.)", "bold cyan"), ": ")
        with mock.patch("builtins.input", return_value="") as fake_input:
            module.Prompt.get_input(Console(force_terminal=True, color_system="standard"), prompt, False)
        shown = fake_input.call_args.args[0]
        self.assertIn("\x01\x1b[", shown)
        self.assertIn("\x02", shown)
        self.assertTrue(shown.endswith(": "))

    def load_manifest_helper(self):
        helper = rendered_script("make-manifest.template.py")
        spec = importlib.util.spec_from_file_location("make_manifest_menu_test", helper)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_menu_and_local_source_do_not_look_for_grid_tools(self) -> None:
        # Looking for voms-proxy-init can touch /cvmfs, which blocks on a slow mount.
        module = self.load_manifest_helper()
        with (
            mock.patch.object(module, "parse_args", return_value=mock.Mock(scheduler="slurm")),
            mock.patch.object(module, "grid_tool", side_effect=AssertionError("grid_tool called")),
            mock.patch.object(module, "rucio_sources_unavailable", side_effect=AssertionError("rucio checked")),
            mock.patch.object(module.Prompt, "ask", side_effect=["1"]),
            mock.patch.object(module, "prompt_directory", side_effect=RuntimeError("stop here")),
        ):
            self.assertEqual(module.main(), 2)

    def test_an_unavailable_source_is_explained_and_the_menu_asks_again(self) -> None:
        module = self.load_manifest_helper()
        with (
            mock.patch.object(module, "parse_args", return_value=mock.Mock(scheduler="condor")),
            mock.patch.object(module, "rucio_sources_unavailable", return_value="no Rucio configuration was found"),
            mock.patch.object(module.Prompt, "ask", side_effect=["2", "1"]) as ask,
            mock.patch.object(module, "prompt_directory", side_effect=RuntimeError("stop here")),
            mock.patch.object(module.Console, "print") as show,
        ):
            self.assertEqual(module.main(), 2)
        self.assertEqual(ask.call_count, 2)
        self.assertTrue(any("no Rucio configuration was found" in str(call) for call in show.call_args_list))

    def test_a_blocked_check_gives_up_instead_of_stalling_the_menu(self) -> None:
        import threading

        module = self.load_manifest_helper()
        release = threading.Event()
        self.addCleanup(release.set)
        started = time.monotonic()
        with (
            mock.patch.object(module, "CHECK_SECONDS", 0.2),
            mock.patch.object(module, "rucio_sources_unavailable", side_effect=lambda: release.wait(30)),
        ):
            reason = module.source_unavailable("2")
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("took longer than 0.2 seconds", reason)

    def test_pressing_enter_on_a_default_ends_the_line(self) -> None:
        try:
            import pty
        except ImportError:
            self.skipTest("a pseudo-terminal is not available")
        helper = rendered_script("make-manifest.template.py")
        child, descriptor = pty.fork()
        if child == 0:
            os.environ.update(TERM="xterm-256color", COLUMNS="120", LINES="40")
            os.execv(sys.executable, [sys.executable, "-B", str(helper)])

        def read_until(marker: bytes, seconds: float) -> bytes:
            seen = b""
            deadline = time.time() + seconds
            while marker not in seen and time.time() < deadline:
                if select.select([descriptor], [], [], 0.2)[0]:
                    try:
                        seen += os.read(descriptor, 4096)
                    except OSError:
                        break
            return seen

        try:
            read_until(b"(1)", 60)
            os.write(descriptor, b"\r")
            after_enter = read_until(b"Downloaded-data directory", 20)
        finally:
            os.kill(child, 9)
            os.waitpid(child, 0)
            os.close(descriptor)
        self.assertIn(b"\r\nDownloaded-data directory", after_enter)


class ManifestHelperTest(unittest.TestCase):
    def test_generated_converter_uses_local_reader_and_splits_constituents(self) -> None:
        source = build_python(WizardState())

        self.assertIn('handler=up.source.file.MemmapSource', source)
        self.assertIn('aliases.pop("Const", None)', source)

    def test_directory_mode_writes_local_root_paths(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "download"
            root.mkdir()
            input_file = root / "DAOD_JETMOD1.1.pool.root"
            input_file.write_bytes(b"x" * 1025)
            manifest = Path(temporary) / "inputs.txt"

            result = subprocess.run(
                [sys.executable, "-B", str(helper)],
                check=False,
                text=True,
                capture_output=True,
                input=f"1\n{root}\n{manifest}\n",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(manifest.read_text(), f"{input_file}\n")

    def test_bundle_contains_manifest_helper(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            _, _, bundle = write_bundle(WizardState(), Path(temporary))
            with tarfile.open(bundle) as archive:
                names = archive.getnames()
                self.assertIn("pcdf-ntuple/code/make-manifest.py", names)
                self.assertIn("pcdf-ntuple/run-pcdf.sh", names)
                self.assertIn("pcdf-ntuple/code/run-pcdf.py", names)
                for directory in ("code", "output", "logs"):
                    self.assertIn(f"pcdf-ntuple/{directory}", names)
                self.assertNotIn("pcdf-ntuple/input", names)
                helper = archive.extractfile("pcdf-ntuple/code/make-manifest.py")
                self.assertIsNotNone(helper)
                self.assertIn(b'"rich", "rucio-clients"', helper.read())
                readme = archive.extractfile("pcdf-ntuple/README_SUBMIT.md")
                self.assertIsNotNone(readme)
                self.assertIn(b"downloaded through a NERSC DTN", readme.read())
                launcher = archive.extractfile("pcdf-ntuple/code/run-pcdf.py")
                self.assertIsNotNone(launcher)
                launcher_text = launcher.read()
                self.assertIn(b'manifest_scheduler = "condor"', launcher_text)
                self.assertIn(b'"--scheduler", manifest_scheduler', launcher_text)

    def test_bundle_archive_does_not_include_existing_runtime_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary)
            runtime_output = output_dir / BUNDLE_ROOT_NAME / "output"
            runtime_output.mkdir(parents=True)
            (runtime_output / "previous.parquet").write_bytes(b"old result")

            _, _, bundle = write_bundle(WizardState(), output_dir)

            with tarfile.open(bundle) as archive:
                self.assertNotIn("pcdf-ntuple/output/previous.parquet", archive.getnames())

    def test_wizard_text_entries_are_present_and_filled(self) -> None:
        for key in (
            "bundle.format-note-physlite", "bundle.format-note-jetmod1", "bundle.sample-note-data",
            "bundle.sample-note-simulation", "bundle.manifest-description-condor",
            "bundle.manifest-description-slurm", "bundle.file-lines-condor", "bundle.file-lines-slurm",
            "bundle.file-lines-workflow", "bundle.section-condor", "bundle.section-slurm", "bundle.section-no-batch",
        ):
            with self.subTest(key=key):
                self.assertTrue(wizard_text(key).strip())
        self.assertNotIn("{{", build_readme(WizardState(scheduler="condor")))

    def test_readme_names_the_scheduler_files_and_separates_sections(self) -> None:
        condor = build_readme(WizardState(scheduler="condor"))
        slurm = build_readme(WizardState(scheduler="slurm"))
        self.assertIn("code/run-pcdf-condor-job.sh", condor)
        self.assertNotIn("code/run-pcdf-condor-job.sh", slurm)
        self.assertIn("folder.\n\nHTCondor run\n", condor)
        self.assertIn("folder.\n\nPerlmutter run\n", slurm)

    def test_bundle_ships_the_configured_output_directory(self) -> None:
        cases = {
            "./results/run1": ("pcdf-ntuple/results/run1/", True),
            "../elsewhere": (None, False),
            "/scratch/out": (None, False),
        }
        for output_base, (expected, _) in cases.items():
            with self.subTest(output_base=output_base), tempfile.TemporaryDirectory() as temporary:
                _, _, bundle = write_bundle(WizardState(output_base=output_base), Path(temporary))
                with tarfile.open(bundle) as archive:
                    names = archive.getnames()
                    self.assertNotIn("pcdf-ntuple/output/", names)
                    if expected:
                        self.assertIn(expected.rstrip("/"), names)
                    readme = archive.extractfile("pcdf-ntuple/README_SUBMIT.md").read().decode()
                self.assertIn(f"- {expected.removeprefix('pcdf-ntuple/') if expected else output_base}", readme)

    def test_rendered_readme_has_no_placeholders_and_separated_sections(self) -> None:
        for scheduler, heading in (("slurm", "Perlmutter run"), ("condor", "HTCondor run")):
            with self.subTest(scheduler=scheduler):
                readme = build_readme(WizardState(scheduler=scheduler))
                self.assertNotIn("{{", readme)
                self.assertIn(f"\n\n{heading}\n{'-' * len(heading)}\n", readme)
                self.assertIn("64-bit unsigned integer", readme)

    def test_htcondor_bundle_queues_one_shared_filesystem_job_per_input(self) -> None:
        state = WizardState(
            scheduler="condor",
            manifest="./inputs.txt",
            output_base="./output",
            condor_cpus=2,
            condor_memory_mb=6144,
            condor_disk_mb=8192,
            condor_requirements='OpSysAndVer == "AlmaLinux9"',
        )
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary)
            _, submit_file, bundle = write_bundle(state, output_dir)
            submit_text = submit_file.read_text()
            self.assertEqual(submit_file.name, "submit-pcdf-ntuple.condor")
            self.assertIn("request_cpus = 2", submit_text)
            self.assertIn("request_memory = 6144 MB", submit_text)
            self.assertIn("request_disk = 8192 MB", submit_text)
            self.assertIn('requirements = OpSysAndVer == "AlmaLinux9"', submit_text)
            self.assertIn('queue input_file from "inputs.txt"', submit_text)
            self.assertIn("should_transfer_files = NO", submit_text)
            with tarfile.open(bundle) as archive:
                names = archive.getnames()
                self.assertIn("pcdf-ntuple/code/submit-pcdf-ntuple.condor", names)
                self.assertIn("pcdf-ntuple/code/run-pcdf-condor-job.sh", names)
                self.assertNotIn("pcdf-ntuple/code/submit-pcdf-ntuple.slurm", names)
                readme = archive.extractfile("pcdf-ntuple/README_SUBMIT.md")
                self.assertIsNotNone(readme)
                self.assertNotIn(b"downloaded through a NERSC DTN", readme.read())

    def test_htcondor_bundle_runs_conversions_locally(self) -> None:
        state = WizardState(scheduler="condor", manifest="./inputs.txt", condor_cpus=1)
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            write_bundle(state, temporary_path)
            bundle = temporary_path / BUNDLE_ROOT_NAME
            inputs = temporary_path / "download"
            inputs.mkdir()
            for number in (1, 2):
                (inputs / f"DAOD_JETMOD1.1._00000{number}.pool.root.1").write_bytes(b"x" * 1025)

            # A stand-in uv writes the manifest in place of the interactive
            # helper, which has its own tests, and records every other command
            # instead of converting anything.
            listing = "".join(f"{path}\\n" for path in sorted(inputs.iterdir()))
            fake_bin = temporary_path / "bin"
            fake_bin.mkdir()
            uv_log = temporary_path / "uv.log"
            fake_uv = fake_bin / "uv"
            fake_uv.write_text(
                "#!/bin/bash\n"
                'if [[ "$2" == *make-manifest.py ]]; then '
                f"printf '{listing}' > inputs.txt; exit 0; fi\n"
                f'echo "$*" >> {uv_log}\n'
            )
            fake_uv.chmod(0o755)
            environment = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"}

            result = subprocess.run(
                [sys.executable, "-B", str(bundle / "code" / "run-pcdf.py"), "--local"],
                check=False,
                text=True,
                capture_output=True,
                cwd=bundle,
                env=environment,
                input="y\n2\n",
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = uv_log.read_text().splitlines()
            self.assertIn("run ./code/ntuple-maker-jetmod1.py --help", calls)
            self.assertIn(
                f"run ./code/ntuple-maker-jetmod1.py {bundle}/inputs.txt -o output --prepare-metadata --workers 2", calls
            )
            conversions = sorted(
                call for call in calls if not call.endswith(("--help", "--workers 2"))
            )
            self.assertEqual(
                conversions,
                [
                    f"run ./code/ntuple-maker-jetmod1.py {inputs}/DAOD_JETMOD1.1._00000{number}.pool.root.1 -o output"
                    for number in (1, 2)
                ],
            )
            self.assertEqual(len(list((bundle / "logs").glob("pcdf-ntuple-local-*.out"))), 2)

    def test_simulation_config_has_one_weight_and_the_random_run_number(self) -> None:
        simulation = WizardState(sample_type="MC").selected_config()["objects"]["Event"]
        self.assertIn("weight", simulation["aliases"])
        self.assertEqual(simulation["aliases"]["runNumber"], "EventInfoAuxDyn.RandomRunNumber")
        self.assertEqual(simulation["columns"]["weight"]["unit"], "dimensionless")
        for name in ("mcWeight", "pileupWeight", "sumOfWeights"):
            self.assertNotIn(name, simulation["aliases"])

    def test_collision_data_keeps_the_recorded_run_number_and_no_weight(self) -> None:
        data = WizardState(sample_type="DATA").selected_config()["objects"]["Event"]
        self.assertEqual(data["aliases"]["runNumber"], "EventInfoAuxDyn.runNumber")
        self.assertNotIn("weight", data["aliases"])
        self.assertNotIn("mcChannelNumber", data["aliases"])

    def test_an_empty_columns_section_is_replaced_by_the_current_descriptions(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here")
        source = build_python(WizardState(sample_type="MC"))
        namespace: dict[str, object] = {"__name__": "converter_for_test"}
        # Run only the metadata helpers, which need nothing beyond PyYAML.
        start = source.index("DATASETS_BEGIN =")
        stop = source.index("def check_links_in_range(")
        header = source[: source.index("def message(")]
        exec("import os, re\nfrom pathlib import Path\nimport click, yaml\n", namespace)
        exec(header[header.index("OBJECTS ="):], namespace)
        exec(source[source.index("def message("): source.index("JET_LINK_ALIASES")], namespace)
        exec(source[start:stop], namespace)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.yaml"
            path.write_text("# mine\n\ncolumns: {}\n\nproduction: test\n")
            namespace["write_metadata"](path, {})
            result = yaml.safe_load(path.read_text())
        self.assertIn("weight", result["columns"]["Event"])
        self.assertEqual(result["production"], "test")

    def test_slurm_script_prepares_metadata_before_converting(self) -> None:
        text = build_slurm(WizardState(), Path("."))
        self.assertIn('"$INPUT_MANIFEST" -o "$OUTPUT_BASE" --prepare-metadata', text)

    def test_htcondor_requirements_are_optional(self) -> None:
        submit_text = build_condor(WizardState(scheduler="condor"), Path("."))
        self.assertNotIn("requirements =", submit_text)

    def test_htcondor_default_memory_is_two_gibibytes_per_file(self) -> None:
        submit_text = build_condor(WizardState(scheduler="condor"), Path("."))
        self.assertIn("request_memory = 2048 MB", submit_text)

    def test_rucio_mode_strips_the_proxy_from_replica_pfns(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            package = workspace / "rucio"
            package.mkdir()
            (workspace / "rucio" / "__init__.py").write_text("")
            (package / "client.py").write_text(
                "import os\n"
                "class Client:\n"
                "    def list_replicas(self, dids, rse_expression):\n"
                "        assert dids == [{'scope': 'user.alice', 'name': 'dataset'}]\n"
                "        assert rse_expression == 'NERSC_LOCALGROUPDISK'\n"
                "        assert os.environ['RUCIO_CONFIG'].endswith('current/etc/rucio.cfg')\n"
                "        assert os.environ['RUCIO_AUTH_TYPE'] == 'x509_proxy'\n"
                "        assert os.environ['RUCIO_CLIENT_PROXY'] == os.environ['X509_USER_PROXY']\n"
                "        assert os.environ['X509_CERT_DIR'].endswith('grid-security-emi/certificates')\n"
                "        return iter([{'pfns': {'root://slac-proxy.example:1094//global/cfs/cdirs/m1234/atlas/file.root': {}}}])\n"
            )
            manifest = workspace / "inputs.txt"
            proxy = workspace / "x509up"
            proxy.write_text("test proxy")
            environment = {
                "PYTHONPATH": str(workspace),
                "PYTHONDONTWRITEBYTECODE": "1",
                "X509_USER_PROXY": str(proxy),
            }

            result = subprocess.run(
                [sys.executable, "-B", str(helper)],
                check=False,
                text=True,
                capture_output=True,
                env=environment,
                input=f"2\nuser.alice:dataset\n{manifest}\n",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(manifest.read_text(), "/global/cfs/cdirs/m1234/atlas/file.root\n")

    def test_rucio_mode_explains_how_to_create_a_missing_proxy(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            environment = {
                "PYTHONDONTWRITEBYTECODE": "1",
                "X509_USER_PROXY": str(Path(temporary) / "missing-proxy"),
            }

            result = subprocess.run(
                [sys.executable, "-B", str(helper)],
                check=False,
                text=True,
                capture_output=True,
                env=environment,
                input="2\nuser.alice:dataset\nn\n",
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("lsetup emi", result.stdout)
            self.assertIn("voms-proxy-init -voms atlas", result.stdout)
            self.assertNotIn("lsetup rucio", result.stdout)

    def test_rucio_mode_preserves_existing_authentication_configuration(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            package = workspace / "rucio"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "client.py").write_text(
                "import os\n"
                "class Client:\n"
                "    def list_replicas(self, dids, rse_expression):\n"
                "        assert os.environ['RUCIO_AUTH_TYPE'] == 'oidc'\n"
                "        assert os.environ['RUCIO_ACCOUNT'] == 'alice'\n"
                "        return iter([{'pfns': {'root://proxy//global/cfs/file.root': {}}}])\n"
            )
            manifest = workspace / "inputs.txt"
            environment = {
                "PYTHONPATH": str(workspace),
                "PYTHONDONTWRITEBYTECODE": "1",
                "RUCIO_AUTH_TYPE": "oidc",
                "RUCIO_ACCOUNT": "alice",
            }

            result = subprocess.run(
                [sys.executable, "-B", str(helper)],
                check=False,
                text=True,
                capture_output=True,
                env=environment,
                input=f"2\nuser.alice:dataset\n{manifest}\n",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(manifest.read_text(), "/global/cfs/file.root\n")

    def test_rucio_mode_creates_a_proxy_with_a_child_scratch_directory(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            atlas_root = workspace / "atlas"
            config = atlas_root / "x86_64" / "rucio-clients" / "current" / "etc" / "rucio.cfg"
            config.parent.mkdir(parents=True)
            config.write_text("[client]\n")
            initializer = atlas_root / "wrappers" / "gridMW" / "voms-proxy-init"
            initializer.parent.mkdir(parents=True)
            initializer.write_text(
                "#!/bin/sh\n"
                "test -n \"$ALRB_tmpScratch\" || exit 19\n"
                ": > \"$X509_USER_PROXY\"\n"
            )
            initializer.chmod(0o755)
            package = workspace / "rucio"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "client.py").write_text(
                "class Client:\n"
                "    def list_replicas(self, dids, rse_expression):\n"
                "        return iter([{'pfns': {'root://proxy//global/cfs/file.root': {}}}])\n"
            )
            proxy = workspace / "x509up"
            manifest = workspace / "inputs.txt"
            environment = {
                "ATLAS_LOCAL_ROOT_BASE": str(atlas_root),
                "PYTHONPATH": str(workspace),
                "PYTHONDONTWRITEBYTECODE": "1",
                "X509_USER_PROXY": str(proxy),
            }

            result = subprocess.run(
                [sys.executable, "-B", str(helper)],
                check=False,
                text=True,
                capture_output=True,
                env=environment,
                input=f"2\nuser.alice:dataset\ny\n{manifest}\n",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(manifest.read_text(), "/global/cfs/file.root\n")

    def test_slurm_mode_can_download_a_dataset_through_a_dtn(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            home = workspace / "home"
            scratch = workspace / "scratch"
            atlas_root = workspace / "atlas"
            binary_directory = workspace / "bin"
            for directory in (home, scratch, binary_directory):
                directory.mkdir()

            initializer = atlas_root / "wrappers" / "gridMW" / "voms-proxy-init"
            proxy_info = atlas_root / "wrappers" / "gridMW" / "voms-proxy-info"
            initializer_log = workspace / "proxy-initializer-arguments.txt"
            initializer.parent.mkdir(parents=True)
            initializer.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$@\" > {initializer_log}\n"
                "while [ \"$#\" -gt 0 ]; do\n"
                "  if [ \"$1\" = -out ]; then shift; proxy=$1; fi\n"
                "  shift\n"
                "done\n"
                ": > \"$proxy\"\n"
            )
            proxy_info.write_text(
                "#!/bin/sh\n"
                "case \" $* \" in\n"
                "  *\" -vo \"*) echo atlas;;\n"
                "  *\" -timeleft \"*) echo 86400;;\n"
                "esac\n"
            )
            initializer.chmod(0o755)
            proxy_info.chmod(0o755)

            ssh_log = workspace / "ssh-arguments.txt"
            downloaded = scratch / "pcdf-rucio" / "user.alice.dataset" / "DAOD_JETMOD1.test.pool.root"
            ssh = binary_directory / "ssh"
            ssh.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$@\" > {ssh_log}\n"
                f"mkdir -p {downloaded.parent}\n"
                f"dd if=/dev/zero of={downloaded} bs=1025 count=1 status=none\n"
            )
            ssh.chmod(0o755)

            manifest = workspace / "inputs.txt"
            environment = {
                "ATLAS_LOCAL_ROOT_BASE": str(atlas_root),
                "HOME": str(home),
                "PATH": f"{binary_directory}:{os.environ['PATH']}",
                "PYTHONDONTWRITEBYTECODE": "1",
                "SCRATCH": str(scratch),
            }
            result = subprocess.run(
                [sys.executable, "-B", str(helper), "--scheduler", "slurm"],
                check=False,
                text=True,
                capture_output=True,
                env=environment,
                input=(
                    "3\n"
                    "user.alice:user.alice.dataset\n"
                    "alice\n"
                    "\n"
                    "\n"
                    "\n"
                    "y\n"
                    f"{manifest}\n"
                ),
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(manifest.read_text(), f"{downloaded}\n")
            proxy = home / ".cache" / "pcdf" / "credentials" / f"x509up_u{os.getuid()}"
            self.assertTrue(proxy.is_file())
            self.assertEqual(proxy.stat().st_mode & 0o777, 0o600)
            initializer_arguments = initializer_log.read_text()
            self.assertIn("-voms\natlas\n-valid\n12:00\n-out\n", initializer_arguments)
            self.assertIn(str(proxy), initializer_arguments)
            ssh_arguments = ssh_log.read_text()
            self.assertIn("dtn01.nersc.gov", ssh_arguments)
            self.assertIn("user.alice:user.alice.dataset", ssh_arguments)
            self.assertIn("alice", ssh_arguments)
            self.assertIn(str(proxy), ssh_arguments)

    def test_condor_mode_does_not_offer_dtn_download(self) -> None:
        helper = rendered_script("make-manifest.template.py")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "download"
            root.mkdir()
            input_file = root / "DAOD_JETMOD1.1.pool.root"
            input_file.write_bytes(b"x" * 1025)
            manifest = Path(temporary) / "inputs.txt"

            result = subprocess.run(
                [sys.executable, "-B", str(helper), "--scheduler", "condor"],
                check=False,
                text=True,
                capture_output=True,
                input=f"1\n{root}\n{manifest}\n",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("NERSC DTN", result.stdout)


if __name__ == "__main__":
    unittest.main()
