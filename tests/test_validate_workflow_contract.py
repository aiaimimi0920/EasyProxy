import unittest
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validate.yml"
REUSABLE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "reusable-validate.yml"
CLOUDFLARE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "deploy-cloudflare.yml"
BACKUP_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "backup-misub.yml"
RESTORE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "restore-misub.yml"
ROTATE_ECH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "rotate-ech-token.yml"
AGGREGATOR_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "deploy-aggregator.yml"
PUBLISH_GHCR_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "publish-ghcr-images.yml"
ROOT_TEST_REQUIREMENTS = REPO_ROOT / "requirements-ci.txt"


class ValidateWorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")
        cls.reusable_workflow = REUSABLE_WORKFLOW.read_text(encoding="utf-8")
        cls.shared = yaml.safe_load(cls.reusable_workflow)
        cls.steps = cls.shared["jobs"]["validate"]["steps"]
        cls.cloudflare_workflow = CLOUDFLARE_WORKFLOW.read_text(encoding="utf-8")
        cls.backup_workflow = BACKUP_WORKFLOW.read_text(encoding="utf-8")
        cls.restore_workflow = RESTORE_WORKFLOW.read_text(encoding="utf-8")
        cls.rotate_ech_workflow = ROTATE_ECH_WORKFLOW.read_text(encoding="utf-8")
        cls.aggregator_workflow = AGGREGATOR_WORKFLOW.read_text(encoding="utf-8")
        cls.publish_ghcr_workflow = PUBLISH_GHCR_WORKFLOW.read_text(encoding="utf-8")
        cls.root_test_requirements = ROOT_TEST_REQUIREMENTS.read_text(encoding="utf-8").splitlines()

    def test_refresh_keeps_environment_and_lock_without_deployments(self):
        for component, job in (("aggregator", "refresh"), ("guest", "refresh-guest")):
            path = WORKFLOW.with_name(f"sba-{component}-refresh.yml")
            wf = yaml.safe_load(path.read_text(encoding="utf-8"))
            task = wf["jobs"][job]
            self.assertEqual(task["environment"], {"name": "${{ matrix.environment }}", "deployment": False})
            self.assertEqual(task["concurrency"], {"group": "easyproxy-sba-refresh-${{ matrix.environment }}",
                                                   "cancel-in-progress": False})
            self.assertIn("EASYPROXY_SBA_REFRESH_REGISTRY", task["strategy"]["matrix"]["environment"])

    def test_root_ci_checks_go_format_and_vet(self):
        self.assertIn("uses: ./.github/workflows/reusable-validate.yml", self.workflow)
        self.assertIn("python scripts/check-go-format.py", self.reusable_workflow)
        self.assertIn("go vet ./...", self.reusable_workflow)
        self.assertIn("topology validate", self.reusable_workflow)

    def test_read_only_preflights_keep_their_original_test_matrix(self):
        inputs = self.shared["on"]["workflow_call"]["inputs"]
        defaults = {key: spec["default"] for key, spec in inputs.items()}
        self.assertEqual(self.shared["permissions"], {"contents": "read"})
        self.assertNotIn("secrets.", self.reusable_workflow)
        for text, job, expected in (
            (self.workflow, "validate", {"repository_checks", "frontend", "misub"}),
            (self.publish_ghcr_workflow, "preflight", {"frontend", "misub"}),
            (self.cloudflare_workflow, "preflight", {"cloudflare", "misub"}),
            (self.aggregator_workflow, "preflight", set()),
        ):
            workflow = yaml.safe_load(text)
            caller = workflow["jobs"][job]
            with self.subTest(workflow=workflow["name"]):
                self.assertEqual(caller["uses"], "./.github/workflows/reusable-validate.yml")
                self.assertNotIn("secrets", caller)
                self.assertEqual(caller.get("permissions", workflow["permissions"]), {"contents": "read"})
                flags = defaults | caller.get("with", {})
                self.assertEqual({key for key, enabled in flags.items() if enabled}, expected)
                self.assertNotIn("python -m pytest -q tests", text)
                for name, downstream in workflow["jobs"].items():
                    if name.startswith("deploy") or name == "publish":
                        self.assertEqual(downstream["needs"], "preflight")

    def test_preflight_command_guards(self):
        commands = {(s.get("working-directory"), s["run"]): s.get("if") for s in self.steps if "run" in s}
        for command in ("python -m pip install -r requirements-ci.txt", "python -m pytest -q tests",
                        'python -m unittest discover -s "upstreams/aggregator/tests" -p "test_*.py" -v'):
            self.assertIsNone(commands[None, command])
        self.assertIsNone(commands["service/base", "go test -count=1 ./..."])
        self.assertEqual(commands["tools/easyproxyctl", "go test -count=1 ./..."], "inputs.repository_checks || inputs.cloudflare")
        self.assertEqual(commands["upstreams/ech-workers", "go test -count=1 ./..."], "inputs.cloudflare")
        self.assertEqual(commands["upstreams/misub", "npm run test:run"], "inputs.misub")
        for command in ("npm ci", "npm run test", "npm run lint", "npm run build"):
            self.assertEqual(commands["service/base/frontend", command], "inputs.frontend")
        self.assertEqual(self.shared["jobs"]["native-tun-e2e"]["if"], "inputs.repository_checks")
        self.assertNotIn('python -m unittest discover -s "tests"', self.reusable_workflow)
        self.assertTrue(any(requirement.startswith("pytest") for requirement in self.root_test_requirements))
        self.assertIn("websockets", self.root_test_requirements)

    def test_root_ci_rejects_uncommitted_generated_assets(self):
        self.assertIn("git diff --exit-code", self.reusable_workflow)
        self.assertNotIn("secrets: inherit", self.workflow)

    def test_cloudflare_deploy_attaches_ech_to_runtime_profile(self):
        self.assertIn('--attach-profile-id "${runtime_profile_id}"', self.cloudflare_workflow)

    def test_cloudflare_preflight_uses_highest_required_go_version(self):
        setup = next(step["with"] for step in self.steps if step.get("uses", "").startswith("actions/setup-go@"))
        def version(path):
            lines = (REPO_ROOT / path).read_text(encoding="utf-8").splitlines()
            return tuple(map(int, next(line.split()[1] for line in lines if line.startswith("go ")).split(".")))

        modules = ["service/base", "tools/easyproxyctl", "upstreams/ech-workers"]
        self.assertEqual(version(setup["go-version-file"]), max(version(f"{m}/go.mod") for m in modules))
        self.assertEqual(set(setup["cache-dependency-path"].splitlines()), {f"{m}/go.sum" for m in modules})

    def test_ghcr_only_publisher_can_write_and_caches_are_per_image(self):
        jobs = yaml.safe_load(self.publish_ghcr_workflow)["jobs"]
        self.assertEqual(jobs["publish"]["permissions"]["packages"], "write")
        self.assertEqual(jobs["runtime-e2e"]["permissions"]["packages"], "read")
        builds = [s["with"] for s in jobs["publish"]["steps"] if s.get("id") in {"build_service", "build_worker"}]
        self.assertEqual(len({b["cache-from"] for b in builds}), 2)
        for build in builds:
            self.assertIn("scope=", build["cache-from"])
            self.assertEqual(build["cache-to"], build["cache-from"] + ",mode=max,ignore-error=true")
            self.assertIs(build["push"], True)

    def test_each_wrangler_action_receives_the_cloudflare_token_input(self):
        action = "uses: cloudflare/wrangler-action@v3"
        token_input = "apiToken: ${{ secrets.CLOUDFLARE_API_TOKEN }}"
        self.assertGreater(self.cloudflare_workflow.count(action), 0)
        self.assertEqual(
            self.cloudflare_workflow.count(action),
            self.cloudflare_workflow.count(token_input),
        )

    def test_profile_sync_requires_the_selected_deployment_to_succeed(self):
        self.assertIn(
            "inputs.target == 'misub-pages' && needs.deploy-misub-pages.result == 'success'",
            self.cloudflare_workflow,
        )
        self.assertNotIn(
            "needs.deploy-misub-pages.result == 'success' || needs.deploy-misub-pages.result == 'skipped'",
            self.cloudflare_workflow,
        )

    def test_misub_update_backs_up_before_migration_and_deploy(self):
        authority = self.cloudflare_workflow.index("configure_misub_pages_authority.py")
        backup = self.cloudflare_workflow.index("cloud backup")
        retained = self.cloudflare_workflow.index("Retain encrypted pre-update backup")
        migration = self.cloudflare_workflow.index("d1 migrations apply")
        deploy = self.cloudflare_workflow.index("pages deploy dist")
        self.assertLess(backup, retained)
        self.assertLess(retained, authority)
        self.assertLess(authority, migration)
        self.assertLess(migration, deploy)

    def test_misub_deploy_disables_competing_git_deployments(self):
        self.assertIn("Enforce GitHub Actions as MiSub deployment authority", self.cloudflare_workflow)
        self.assertIn("configure_misub_pages_authority.py", self.cloudflare_workflow)

    def test_misub_deploy_installs_pages_authority_dependency(self):
        misub_job = self.cloudflare_workflow.split("  deploy-misub-pages:", 1)[1]
        install = misub_job.index("python -m pip install PyYAML requests")
        authority = misub_job.index("configure_misub_pages_authority.py")

        self.assertLess(install, authority)

    def test_cloudflare_workflow_does_not_pass_runtime_secrets_in_argv(self):
        workflows = self.cloudflare_workflow + self.backup_workflow + self.restore_workflow
        for option in ("--admin-password", "--manifest-token", "--access-token", "--token"):
            self.assertNotIn(option, workflows)

    def test_runtime_validation_pulls_published_digest_before_audit_can_rebuild(self):
        publish, runtime = self.publish_ghcr_workflow.split("  runtime-e2e:", 1)
        self.assertIn("service_digest: ${{ steps.build_service.outputs.digest }}", publish)
        self.assertIn("SERVICE_DIGEST: ${{ needs.publish.outputs.service_digest }}", runtime)
        pull = runtime.index('docker pull "${SERVICE_IMAGE}@${SERVICE_DIGEST}"')
        tag = runtime.index('docker tag "${SERVICE_IMAGE}@${SERVICE_DIGEST}" "${SERVICE_IMAGE}:${RELEASE_TAG}"')
        self.assertLess(pull, tag)
        self.assertLess(tag, runtime.index("validate-easy-proxy-runtime.ps1"))

    def test_runtime_artifacts_publish_only_successful_top_level_reports(self):
        runtime_job = self.publish_ghcr_workflow.split("  runtime-e2e:", 1)[1]
        self.assertNotIn("sudo chmod -R", runtime_job)
        self.assertNotIn("continue-on-error", runtime_job)
        run = "${{ github.run_id }}-${{ github.run_attempt }}"
        reports = [
            ("runtime", "easy-proxy-runtime-validation", "runtime", "summary.json"),
            ("profiles", "local-server-device-profile-validation", "local-server", "evidence.json"),
        ]
        uploads = runtime_job.split("      - name: Upload ")[1:]
        self.assertEqual(len(uploads), len(reports))
        for upload, (step, root, prefix, report) in zip(uploads, reports):
            validation_id = f"{prefix}-{run}"
            self.assertIn(f'-ValidationId "{validation_id}"', runtime_job)
            self.assertIn(f"steps.{step}.outcome == 'success'", upload)
            paths = [line.strip() for line in upload.splitlines() if line.strip().startswith("path:")]
            self.assertEqual(paths, [f"path: tmp/{root}/{validation_id}/{report}"])
            self.assertIn("if-no-files-found: error", upload)

    def test_digest_recheck_cannot_push_or_substitute_another_image(self):
        workflow = yaml.safe_load(self.publish_ghcr_workflow)
        self.assertIn('verify-service', workflow['on']['workflow_dispatch']['inputs']['target']['options'])
        self.assertEqual(workflow['jobs']['publish']['if'], "inputs.target != 'verify-service'")
        job = workflow['jobs']['runtime-e2e']
        self.assertEqual(job['permissions'], {'contents': 'read', 'packages': 'read'})
        self.assertIn("needs.preflight.result == 'success'", job['if'])
        self.assertIn("needs.publish.result == 'skipped'", job['if'])
        step = next(s for s in job['steps'] if s['name'].startswith('Pull the published service'))['run']
        for guard in ('refs/heads/${DEFAULT_BRANCH}', '^sha256:[a-f0-9]{64}$', 'Service tag digest mismatch'):
            self.assertLess(step.index(guard), step.index('docker pull'))

    def test_misub_resources_use_strict_lifecycle_cli(self):
        script = "scripts/resolve-misub-resources.sh"
        self.assertIn(f"run: bash {script}", self.cloudflare_workflow)
        resolver = (REPO_ROOT / script).read_text(encoding="utf-8")
        resolve = resolver.index('easyproxyctl" cloud "$mode"')
        verify = resolver.index('easyproxyctl" cloud verify')
        self.assertLess(resolve, verify)
        self.assertLess(verify, resolver.index('>> "$GITHUB_OUTPUT"'))
        self.assertNotIn("continuing in case the project already exists", self.cloudflare_workflow + resolver)

    def test_lifecycle_workflows_build_easyproxyctl_entrypoint(self):
        for workflow in (
            self.cloudflare_workflow,
            self.backup_workflow,
            self.restore_workflow,
        ):
            self.assertIn("go build -o", workflow)
            self.assertIn("./cmd/easyproxyctl", workflow)

    def test_restore_defaults_to_drill_and_keeps_durable_cleanup_identity(self):
        self.assertIn("default: drill", self.restore_workflow)
        self.assertIn("DRILL_TARGET_NAME", self.restore_workflow)
        self.assertIn("Refusing ambiguous drill cleanup", self.restore_workflow)
        self.assertIn("environment: easyproxy-misub-restore", self.restore_workflow)

    def test_ordinary_ech_update_preserves_the_canonical_token(self):
        self.assertIn("secrets.ECH_TOKEN", self.cloudflare_workflow)
        self.assertNotIn("ECH_TOKEN_NEXT", self.cloudflare_workflow)
        self.assertIn("verify-cloudflare-worker-identity.py", self.cloudflare_workflow)
        self.assertIn("Prove update is not an implicit token rotation", self.cloudflare_workflow)

    def test_ech_job_installs_verification_dependencies_before_identity_check(self):
        ech_job = self.cloudflare_workflow.split("  deploy-ech-workers-cloudflare:", 1)[1]
        dependency_step = ech_job.index("Install ECH verification dependencies")
        identity_step = ech_job.index("Resolve exact Worker identity")
        self.assertLess(dependency_step, identity_step)
        self.assertIn("python -m pip install requests websockets", ech_job[:identity_step])

    def test_ech_rotation_has_overlap_candidate_revocation_and_rollback(self):
        workflow = self.rotate_ech_workflow
        self.assertIn("environment: easyproxy-ech-rotation", workflow)
        self.assertIn("ECH_TOKEN_PREVIOUS_EXPIRES_AT", workflow)
        self.assertIn("--previous-token accepted", workflow)
        self.assertIn("--candidate-easyproxy-base-url", workflow)
        self.assertIn("Persist the new canonical repository secret", workflow)
        self.assertIn("--previous-token rejected", workflow)
        self.assertIn("Restore the old token and connector after any failure", workflow)

    def test_ech_rotation_does_not_put_tokens_in_process_arguments(self):
        self.assertNotIn("--token", self.rotate_ech_workflow)


if __name__ == "__main__":
    unittest.main()
