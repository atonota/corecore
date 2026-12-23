// Backend delivery line of atonota/corecore. Design: docs/dagitim/ortamlar.md.
//
// A person starts this job by hand ("Build Now"). The job has no trigger: no schedule, no poll and
// no GitHub hook, so Jenkins needs no path from outside (AJA-6694, finding SB-2). It builds main
// only and stops on any other branch.
//
// The job builds one release (images pinned by digest), deploys it to alpha and checks alpha.
// alpha runs tenantless (deploy/environments/alpha.env, ATONOTA_TENANTLESS=1): the Frappe site
// runs on Press, so the release holds only the sign-in product and the sync service, and the
// stage "Move to beta" is skipped. Without that switch beta waits for a person to press the
// button and moves the same release. rc and prod are not in this job: the job
// "atonota-release/atonota-promote" (promote.Jenkinsfile) moves them, because the rc and prod
// keys live only in that Jenkins folder.
//
// Jenkins setup (DevOps owner): Pipeline job "atonota-delivery/atonota-backend", SCM branch */main,
// script path deploy/jenkins/backend.Jenkinsfile, every build trigger off, no shallow clone
// (the stage "Checkout" needs the base commit of the security audit). Plugins:
// Pipeline, Git, GitHub, SSH Agent, Lockable Resources, Pipeline: Milestone Step, Credentials
// Binding, Copy Artifact, Timestamper. Credentials of the folder "atonota-delivery":
// atonota-deploy-ssh-alpha and atonota-deploy-ssh-beta (one key per environment and server user),
// atonota-registry (GHCR user and token). The list is in docs/handoff/jenkins-credentials.md. Agents with label atonota-build: Docker, Python 3.9+, uv,
// curl, ssh on the Tailscale network, Python 3.12 and 3.14 prepared with uv for the gates, ruff
// from dev/requirements-ruff.txt in the uv cache (the gates run uv offline), PANE_PORT and the Docker
// context of dev/press/compose.sh for "Gate: press_tr tests" (the stage builds the Press image and
// runs bench init, so it also needs PyPI, the npm registry and Docker Hub), and HTTPS access to github.com and
// osv-vulnerabilities.storage.googleapis.com for the stage "Security tools".
//
// Every stage after the first one starts from an empty workspace and takes the scripts and the
// release from this build's stashes. A later stage never checks out a newer main.

// DEPLOYING names the environment whose deployment has started. A failure before that point
// (for example a refused promotion check) must not roll back an environment that did not change.
def deployAndCheck(String target) {
    env.DEPLOYING = target
    sshagent(credentials: ["atonota-deploy-ssh-${target}"]) {
        sh "deploy/bin/deploy ${target} release"
        sh "deploy/bin/health ${target} release"
    }
    env.DEPLOYING = ''
}

// The server undoes only the release named here, and only if it changed the environment.
def rollbackAfterFailure(String target) {
    if (env.DEPLOYING != target) {
        echo "No deployment started in ${target}; nothing to roll back."
        return
    }
    def restore = sh(returnStdout: true,
        script: "sed -n 's/^ATONOTA_AUTO_RESTORE_ON_FAILURE=//p' deploy/environments/${target}.env").trim()
    def extra = restore == '1' ? ' --restore-backup' : ''
    sshagent(credentials: ["atonota-deploy-ssh-${target}"]) {
        sh "deploy/bin/rollback ${target} backend --failed ${env.RELEASE_ID}${extra}"
    }
}

def useStashes() {
    deleteDir()
    unstash 'deploy'
    unstash 'release'
    sh "test \"\$(python3 -I deploy/release.py field release/release.json commit)\" = '${env.DEPLOY_COMMIT}'"
}

def promote(String target, String source) {
    useStashes()
    sshagent(credentials: ["atonota-deploy-ssh-${source}"]) {
        sh "rm -rf source && deploy/bin/fetch-current ${source} backend source"
    }
    sh "python3 -I deploy/release.py promote-check release/release.json --target ${target} --source-record source/source-record.json"
    deployAndCheck(target)
}

pipeline {
    agent none
    options {
        skipDefaultCheckout()
        buildDiscarder(logRotator(numToKeepStr: '100', artifactNumToKeepStr: '100'))
        timestamps()
        // The promotion jobs compare a server copy with this build's archived release.json.
        copyArtifactPermission('/atonota-delivery/atonota-promote,/atonota-release/atonota-promote')
    }
    environment {
        ATONOTA_REGISTRY = 'ghcr.io/karacaismail'
    }
    stages {
        stage('Build and alpha') {
            agent { label 'atonota-build' }
            stages {
                stage('Checkout') {
                    steps {
                        script {
                            def scmVars = checkout scm
                            env.DEPLOY_COMMIT = scmVars.GIT_COMMIT
                            // security-audit reads the commit messages after the merge base of
                            // HEAD and refs/heads/backend. This checkout has no such branch, so
                            // the stage creates it. The base is the last successful build, then
                            // the previous build, then the parent commit. A shallow clone has no
                            // base commit: update-ref fails and the build stops here.
                            env.AUDIT_BASE = scmVars.GIT_PREVIOUS_SUCCESSFUL_COMMIT ?: scmVars.GIT_PREVIOUS_COMMIT ?: ''
                            // The job setting names main. This check still holds if that setting changes.
                            if (!(scmVars.GIT_BRANCH in ['origin/main', 'main'])) {
                                error('This job builds only the main branch.')
                            }
                            env.TENANTLESS = sh(returnStdout: true,
                                script: "python3 -I deploy/release.py env-show alpha | sed -n 's/^ATONOTA_TENANTLESS=//p'").trim()
                        }
                        sh 'git update-ref refs/heads/backend "${AUDIT_BASE:-$(git rev-parse --verify HEAD^)}"'
                        stash name: 'deploy', includes: 'deploy/**,brand.env'
                    }
                }
                // security-audit scans the Press lock offline with the pinned OSV-Scanner and a
                // database at most seven days old (review 2, finding 2). Scheduled jobs are not
                // allowed, so every build refreshes a database that is six days old or more.
                stage('Security tools') {
                    steps {
                        sh 'dev/security/osv-setup --if-stale'
                    }
                }
                // Each gate is its own stage, so the build page shows which gate failed. The list
                // equals the table "Jenkins kapıları" in docs/handoff/ci-security.md
                // (test_jenkins_gates.py).
                stage('Gate: deploy tests') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 python -I -m unittest discover -s deploy/tests'
                    }
                }
                stage('Gate: dev tests') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 python -I -m unittest discover -s dev/tests'
                    }
                }
                stage('Gate: security tool tests') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.12 python -B -m unittest discover -s dev/security'
                    }
                }
                // check_boundaries.py reads Python 3.14 syntax. The wrapper stops on an older Python.
                stage('Gate: module boundaries') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 dev/bin/module-boundaries'
                    }
                }
                stage('Gate: naming tests') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 python -B -m unittest discover -s dev/naming/tests'
                    }
                }
                // check_names.py through the reviewed baseline. The base is the audit base of the
                // stage "Checkout": the baseline may not grow against it.
                stage('Gate: naming') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 python -B dev/naming/check_new_names.py --base-ref refs/heads/backend'
                    }
                }
                // Lint and format check of platform_core, press_tr and dev with the pinned ruff.
                // uv pip install checks the hashes of the lock. uv run --with-requirements does not.
                // The environment stays outside the checkout, so the security audit does not scan it.
                stage('Gate: ruff') {
                    steps {
                        sh 'rm -rf "$WORKSPACE_TMP/ruff-env" && uv venv -q --python 3.14 "$WORKSPACE_TMP/ruff-env" && uv pip install -q --offline --require-hashes --python "$WORKSPACE_TMP/ruff-env" -r dev/requirements-ruff.txt && RUFF="$WORKSPACE_TMP/ruff-env/bin/ruff" dev/bin/ruff'
                    }
                }
                // The next three gates run through dev/bin/rule-gates, the committer's command, so
                // Jenkins and the committer run the same check. The base is the audit base of "Checkout".
                // Every rule-bypassing ignore_permissions line holds a G-4 reason.
                stage('Gate: permission reasons') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 dev/bin/rule-gates --base-ref refs/heads/backend permission-reasons'
                    }
                }
                // Tracked files may not grow past the file size limits (dev/gates/limits.json).
                stage('Gate: file size') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 dev/bin/rule-gates --base-ref refs/heads/backend file-size'
                    }
                }
                // The reviewed baselines may only shrink against the base.
                stage('Gate: baseline shrink') {
                    steps {
                        sh 'uv run --no-project --offline --python 3.14 dev/bin/rule-gates --base-ref refs/heads/backend baseline-shrink'
                    }
                }
                stage('Gate: security audit') {
                    steps {
                        sh 'dev/bin/security-audit'
                    }
                }
                stage('Gate: platform_core tests') {
                    steps {
                        sh 'dev/bin/test platform_core'
                    }
                }
                stage('Gate: tr_localization tests') {
                    steps {
                        sh 'dev/bin/test tr_localization'
                    }
                }
                // The press_tr suite on a disposable Press stack. The script removes the stack at the end.
                // run.sh calls python3.14 by name, so the stage runs under uv. The lock keeps two builds
                // from sharing the Compose project fs-press-tr-test-<PANE_PORT>.
                stage('Gate: press_tr tests') {
                    steps {
                        lock(resource: 'atonota-press-tests') {
                            sh 'uv run --no-project --offline --python 3.14 dev/bin/press-tests'
                        }
                    }
                }
                stage('Build release') {
                    steps {
                        withCredentials([usernamePassword(credentialsId: 'atonota-registry',
                                usernameVariable: 'REGISTRY_USER', passwordVariable: 'REGISTRY_TOKEN')]) {
                            sh 'printf %s "$REGISTRY_TOKEN" | docker login ghcr.io --username "$REGISTRY_USER" --password-stdin'
                        }
                        sh 'rm -rf release && GIT_COMMIT="$DEPLOY_COMMIT" ATONOTA_TENANTLESS="$TENANTLESS" deploy/bin/build-release release/release.json'
                        script {
                            env.RELEASE_ID = sh(returnStdout: true,
                                script: 'python3 -I deploy/release.py field release/release.json release_id').trim()
                        }
                        // The release carries the compose files and server scripts of its own commit;
                        // a promotion to rc or prod sends exactly this copy (docs/dagitim/ortamlar.md).
                        sh 'python3 -I deploy/release.py pack-deploy --commit "$DEPLOY_COMMIT" release'
                        archiveArtifacts artifacts: 'release/**', fingerprint: true
                        stash name: 'release', includes: 'release/**'
                    }
                    post {
                        always { sh 'docker logout ghcr.io || true' }
                    }
                }
                stage('Deploy alpha') {
                    steps {
                        milestone(1)
                        lock(resource: 'atonota-alpha') {
                            deployAndCheck('alpha')
                        }
                    }
                    post {
                        failure { rollbackAfterFailure('alpha') }
                    }
                }
            }
        }
        stage('Move to beta') {
            // A tenantless release has no tenant image, and beta runs the full stack.
            when {
                beforeInput true
                expression { env.TENANTLESS != '1' }
            }
            // The input directive waits before the agent is taken, so no agent sits idle.
            input {
                message 'Move this release from alpha to beta?'
                ok 'Move to beta'
                submitter 'atonota-deployers'
            }
            agent { label 'atonota-build' }
            steps {
                milestone(2)
                lock(resource: 'atonota-beta') {
                    promote('beta', 'alpha')
                }
            }
            post {
                failure { rollbackAfterFailure('beta') }
            }
        }
    }
}
