import unittest
from pathlib import Path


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
        cls.cloudflare_workflow = CLOUDFLARE_WORKFLOW.read_text(encoding="utf-8")
        cls.backup_workflow = BACKUP_WORKFLOW.read_text(encoding="utf-8")
        cls.restore_workflow = RESTORE_WORKFLOW.read_text(encoding="utf-8")
        cls.rotate_ech_workflow = ROTATE_ECH_WORKFLOW.read_text(encoding="utf-8")
        cls.aggregator_workflow = AGGREGATOR_WORKFLOW.read_text(encoding="utf-8")
        cls.publish_ghcr_workflow = PUBLISH_GHCR_WORKFLOW.read_text(encoding="utf-8")
        cls.root_test_requirements = ROOT_TEST_REQUIREMENTS.read_text(encoding="utf-8").splitlines()

    def test_root_ci_checks_go_format_and_vet(self):
        self.assertIn("uses: ./.github/workflows/reusable-validate.yml", self.workflow)
        self.assertIn("python scripts/check-go-format.py", self.reusable_workflow)
        self.assertIn("go vet ./...", self.reusable_workflow)
        self.assertIn("topology validate", self.reusable_workflow)

    def test_root_test_workflows_install_shared_dependencies(self):
        for workflow in (
            self.reusable_workflow,
            self.cloudflare_workflow,
            self.aggregator_workflow,
            self.publish_ghcr_workflow,
        ):
            self.assertIn("python -m pip install -r requirements-ci.txt", workflow)
            self.assertIn("python -m pytest -q tests", workflow)
            self.assertNotIn('python -m unittest discover -s "tests"', workflow)
        self.assertTrue(any(requirement.startswith("pytest") for requirement in self.root_test_requirements))
        self.assertIn("websockets", self.root_test_requirements)

    def test_root_ci_rejects_uncommitted_generated_assets(self):
        self.assertIn("git diff --exit-code", self.reusable_workflow)
        self.assertNotIn("secrets: inherit", self.workflow)

    def test_cloudflare_deploy_attaches_ech_to_runtime_profile(self):
        self.assertIn('--attach-profile-id "${runtime_profile_id}"', self.cloudflare_workflow)

    def test_cloudflare_preflight_uses_highest_required_go_version(self):
        self.assertIn("go-version-file: upstreams/ech-workers/go.mod", self.cloudflare_workflow)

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

    def test_misub_resources_use_strict_lifecycle_cli(self):
        self.assertIn('easyproxyctl" cloud "$mode"', self.cloudflare_workflow)
        self.assertIn('easyproxyctl" cloud verify', self.cloudflare_workflow)
        self.assertNotIn("continuing in case the project already exists", self.cloudflare_workflow)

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
