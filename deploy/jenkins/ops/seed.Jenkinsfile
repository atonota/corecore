// Seed job of the operations folder: corecore-ops/seed. Design: AJA-6767 plan, sections 6 and 14.
//
// It reads the command list from main, creates or updates the jobs under corecore-ops/, publishes
// the list as JSON and records the commit it installed. The other jobs read their job file from
// that commit, so a change merged to main does nothing until this job runs again.
//
// Jenkins setup (orchestrator, by hand, once): Pipeline job corecore-ops/seed, SCM
// atonota/corecore branch */main, script path deploy/jenkins/ops/seed.Jenkinsfile, lightweight
// checkout off, no build trigger of any kind. Parameters: REQUEST (string) and MODE (choice:
// preview, run). The job runs as a limited user (Authorize Project plugin, "Run as a specific
// user") who may create jobs only in corecore-ops. The Job DSL step runs in the Groovy sandbox.
//
// The job always asks for a confirmation: the first stage refuses a request without one.
// A start by hand has no signed request and stops in the first stage.
//
// No shell step holds a parameter. Every value reaches a script in an environment variable.

pipeline {
    agent { label 'corecore-ops' }
    options {
        buildDiscarder(logRotator(numToKeepStr: '200'))
        timestamps()
        disableConcurrentBuilds()
        timeout(time: 15, unit: 'MINUTES')
    }
    parameters {
        string(name: 'REQUEST', defaultValue: '', description: 'Signed request of the bot.')
        choice(name: 'MODE', choices: ['preview', 'run'], description: 'preview changes nothing.')
    }
    environment {
        OPS_STATE_DIR = '/var/lib/corecore-ops/state'
        OPS_OUT = 'seed-out'
        OPS_LIST_FILE = 'deploy/jenkins/commands.yaml'
        OPS_CHECKS_FILE = 'seed-out/check-runs.json'
        OPS_REPOSITORY_ROOT = '.'
    }
    stages {
        stage('Check request') {
            steps {
                sh 'rm -rf seed-out .seed-venv && mkdir seed-out'
                withCredentials([file(credentialsId: 'corecore-ops-request-key', variable: 'OPS_REQUEST_KEY_FILE')]) {
                    sh 'python3 -I deploy/jenkins/seed.py request'
                }
            }
        }
        stage('Check commit') {
            steps {
                // The job file itself comes from this checkout, so the commit must be the tip of main.
                sh '''
                    set -eu
                    commit=$(git rev-parse HEAD)
                    test "$commit" = "$(git rev-parse refs/remotes/origin/main)"
                    curl --fail --silent --show-error --max-time 30 \
                        --header 'Accept: application/vnd.github+json' \
                        --output seed-out/check-runs.json \
                        "https://api.github.com/repos/atonota/corecore/commits/$commit/check-runs?per_page=100"
                '''
                sh 'python3 -I deploy/jenkins/seed.py checks'
            }
        }
        stage('Plan') {
            steps {
                // Only this stage needs PyYAML. The version and its hashes are pinned.
                sh '''
                    set -eu
                    uv venv --quiet .seed-venv
                    uv pip install --quiet --python .seed-venv/bin/python --require-hashes \
                        --requirement deploy/jenkins/requirements-seed.txt
                    OPS_COMMIT=$(git rev-parse HEAD) .seed-venv/bin/python -I deploy/jenkins/seed.py plan
                '''
            }
        }
        stage('Install jobs') {
            when { expression { params.MODE == 'run' } }
            steps {
                jobDsl(
                    targets: 'deploy/jenkins/ops/jobs.groovy',
                    sandbox: true,
                    lookupStrategy: 'JENKINS_ROOT',
                    removedJobAction: 'DISABLE',
                    removedViewAction: 'IGNORE',
                    removedConfigFilesAction: 'IGNORE',
                    failOnMissingPlugin: true,
                    failOnSeedCollision: true
                )
                archiveArtifacts(artifacts: 'seed-out/commands.json, seed-out/seed.json', fingerprint: true)
            }
        }
    }
    post {
        cleanup {
            sh 'rm -rf .seed-venv'
        }
    }
}
