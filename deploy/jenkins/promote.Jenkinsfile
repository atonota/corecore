// Manual promotion, rollback and resume of any release kind. Design: docs/dagitim/ortamlar.md.
//
// Two Jenkins jobs run this file, each in its own folder with its own keys:
//   atonota-delivery/atonota-promote  keys alpha and beta: promote to beta, roll back or resume alpha or beta
//   atonota-release/atonota-promote   keys beta, rc and prod: promote to rc or prod, roll back or resume rc or prod
// rc and prod run on the same Press server and differ only by subdomain (HZ-42). They keep their
// own server users and their own keys; an rc change needs the prod approvers (release.py approvers).
// A request for an environment whose key the folder does not hold fails at its first ssh step.
// Jenkins setup (DevOps owner): Pipeline job, SCM atonota/corecore branch */main,
// script path deploy/jenkins/promote.Jenkinsfile, no trigger.
//
// Promotion moves the release that is current and healthy in the previous environment. The server
// only names that release: the files deployed are the copy that Jenkins archived when it built the
// release, and the server copy must be identical to it. The check runs again after the approval,
// because the source environment may change while the request waits. The archived copy also holds
// the compose files and server scripts of the release commit (release.py pack-deploy), so this
// job's own checkout gives only the Jenkins side scripts and the connection settings.
//
// resume: a backend release stopped while migrating and a person finished the migration by hand.
// The server runs the apply script of that pending release (remote/apply --resume), then the
// health check runs as after a promotion.

@groovy.transform.Field
final Map SOURCES = [beta: 'alpha', rc: 'beta', prod: 'rc']
@groovy.transform.Field
final Map JOBS = [backend: '/atonota-delivery/atonota-backend', web: '/atonota-delivery/atonota-web']

def useStash() {
    deleteDir()
    unstash 'deploy'
}

// Returns the id of the release to move. Leaves the archived copy in archive/release.
def checkSource(String source, String target, String job) {
    sshagent(credentials: ["atonota-deploy-ssh-${source}"]) {
        sh "rm -rf server && deploy/bin/fetch-current ${source} ${params.KIND} server"
    }
    // check refuses a build field that is not a whole number before it is used below.
    sh "python3 -I deploy/release.py check server/release.json --env ${source}"
    def build = sh(returnStdout: true, script: 'python3 -I deploy/release.py field server/release.json build').trim()
    sh 'rm -rf archive'
    copyArtifacts(projectName: job, selector: specific(build), filter: 'release/**', target: 'archive',
        fingerprintArtifacts: true)
    sh 'python3 -I deploy/release.py same-release archive/release/release.json server/release.json'
    sh "python3 -I deploy/release.py promote-check archive/release/release.json --target ${target} --source-record server/source-record.json"
    return sh(returnStdout: true, script: 'python3 -I deploy/release.py field archive/release/release.json release_id').trim()
}

pipeline {
    agent none
    options {
        skipDefaultCheckout()
        buildDiscarder(logRotator(numToKeepStr: '200'))
        timestamps()
        disableConcurrentBuilds()
    }
    parameters {
        choice(name: 'ACTION', choices: ['promote', 'rollback', 'rollback-restore', 'resume'],
            description: 'promote: move the previous environment\'s current release. rollback: previous images or web files. rollback-restore: also restore the backup taken before the undone backend release. resume: start the pending backend release after its migration was finished by hand.')
        choice(name: 'KIND', choices: ['backend', 'web'], description: 'Which release line.')
        choice(name: 'ENVIRONMENT', choices: ['beta', 'rc', 'prod', 'alpha'], description: 'Target environment. alpha accepts rollback and resume only.')
    }
    stages {
        stage('Check request') {
            agent { label 'atonota-build' }
            steps {
                script {
                    if (params.ACTION == 'promote' && params.ENVIRONMENT == 'alpha') {
                        error('alpha is filled from main only.')
                    }
                    if (['rollback-restore', 'resume'].contains(params.ACTION) && params.KIND != 'backend') {
                        error("${params.ACTION} applies to backend releases only.")
                    }
                    checkout scm
                    // rc and prod share one server (HZ-42). A deploy user reaches every environment
                    // on its server, so release.py gives rc the prod approvers too.
                    env.APPROVERS = sh(returnStdout: true,
                        script: "python3 -I deploy/release.py approvers ${params.ENVIRONMENT}").trim()
                }
                stash name: 'deploy', includes: 'deploy/**,brand.env'
            }
        }
        stage('Prepare promotion') {
            when { expression { params.ACTION == 'promote' } }
            agent { label 'atonota-build' }
            steps {
                useStash()
                script {
                    env.RELEASE_ID = checkSource(SOURCES[params.ENVIRONMENT], params.ENVIRONMENT, JOBS[params.KIND])
                }
            }
        }
        // The input directives wait before any agent is taken, so no agent sits idle.
        stage('Approve promotion') {
            when {
                beforeInput true
                expression { params.ACTION == 'promote' }
            }
            input {
                message "Move ${env.RELEASE_ID} to ${params.ENVIRONMENT}?"
                ok 'Move'
                submitter "${env.APPROVERS}"
            }
            steps {
                echo "Approved: ${env.RELEASE_ID} to ${params.ENVIRONMENT}"
            }
        }
        stage('Promote') {
            when { expression { params.ACTION == 'promote' } }
            agent { label 'atonota-build' }
            steps {
                useStash()
                lock(resource: "atonota-${params.ENVIRONMENT}") {
                    script {
                        def source = SOURCES[params.ENVIRONMENT]
                        def id = checkSource(source, params.ENVIRONMENT, JOBS[params.KIND])
                        if (id != env.RELEASE_ID) {
                            error("${source} now runs ${id}, not the approved ${env.RELEASE_ID}.")
                        }
                        env.DEPLOYING = params.ENVIRONMENT
                        sshagent(credentials: ["atonota-deploy-ssh-${params.ENVIRONMENT}"]) {
                            sh "deploy/bin/deploy ${params.ENVIRONMENT} archive/release"
                            sh "deploy/bin/health ${params.ENVIRONMENT} archive/release"
                        }
                        env.DEPLOYING = ''
                    }
                }
            }
            post {
                failure {
                    script {
                        // Roll back only when the deployment itself started, and only that release.
                        if (env.DEPLOYING == params.ENVIRONMENT) {
                            sshagent(credentials: ["atonota-deploy-ssh-${params.ENVIRONMENT}"]) {
                                sh "deploy/bin/rollback ${params.ENVIRONMENT} ${params.KIND} --failed ${env.RELEASE_ID}"
                            }
                        }
                    }
                }
            }
        }
        stage('Approve rollback') {
            when {
                beforeInput true
                expression { params.ACTION != 'promote' }
            }
            input {
                message "${params.ACTION} ${params.KIND} in ${params.ENVIRONMENT}?"
                ok 'Run'
                submitter "${env.APPROVERS}"
            }
            steps {
                echo "Approved: ${params.ACTION} ${params.KIND} in ${params.ENVIRONMENT}"
            }
        }
        stage('Roll back') {
            when { expression { ['rollback', 'rollback-restore'].contains(params.ACTION) } }
            agent { label 'atonota-build' }
            steps {
                useStash()
                lock(resource: "atonota-${params.ENVIRONMENT}") {
                    sshagent(credentials: ["atonota-deploy-ssh-${params.ENVIRONMENT}"]) {
                        sh "deploy/bin/rollback ${params.ENVIRONMENT} ${params.KIND}${params.ACTION == 'rollback-restore' ? ' --restore-backup' : ''}"
                    }
                }
            }
        }
        stage('Resume') {
            when { expression { params.ACTION == 'resume' } }
            agent { label 'atonota-build' }
            steps {
                useStash()
                lock(resource: "atonota-${params.ENVIRONMENT}") {
                    script {
                        sshagent(credentials: ["atonota-deploy-ssh-${params.ENVIRONMENT}"]) {
                            sh "rm -rf resumed && deploy/bin/resume ${params.ENVIRONMENT} resumed"
                            env.RELEASE_ID = sh(returnStdout: true,
                                script: 'python3 -I deploy/release.py field resumed/release.json release_id').trim()
                            env.DEPLOYING = params.ENVIRONMENT
                            sh "deploy/bin/health ${params.ENVIRONMENT} resumed"
                        }
                        env.DEPLOYING = ''
                    }
                }
            }
            post {
                failure {
                    script {
                        // A failed resume leaves the release pending for a person. Only a failed
                        // health check after it rolls back, as after a promotion.
                        if (env.DEPLOYING == params.ENVIRONMENT) {
                            sshagent(credentials: ["atonota-deploy-ssh-${params.ENVIRONMENT}"]) {
                                sh "deploy/bin/rollback ${params.ENVIRONMENT} backend --failed ${env.RELEASE_ID}"
                            }
                        }
                    }
                }
            }
        }
    }
}
