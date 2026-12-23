// Job DSL script of the seed job (AJA-7351, plan AJA-6767 section 6).
//
// It creates exactly the jobs of seed-out/seed-plan.json, which deploy/jenkins/seed.py wrote
// after it checked the command list. The seed job runs this script in the Groovy sandbox
// ("Use Groovy Sandbox" of the Job DSL plugin) and as a limited Jenkins user ("Access Control
// for Builds" of the Authorize Project plugin). That user may create jobs only in the
// operations folder, so Jenkins itself refuses a job anywhere else.
//
// Rules of this script:
//   - it reads the plan and nothing else
//   - it creates Pipeline jobs only, and no folder: the folders hold keys
//   - every job reads its job file from the commit the plan records, never from a branch tip
//   - no job has a trigger; a job starts only when the bot starts it
//   - a path that leaves the operations folder stops the run, also when the plan is wrong

import groovy.json.JsonSlurper

def plan = new JsonSlurper().parseText(readFileFromWorkspace('seed-out/seed-plan.json'))

plan.jobs.each { job ->
    if (!job.path.startsWith('corecore-ops/') || job.path.contains('..') || job.path.contains('//')
            || job.path == 'corecore-ops/seed') {
        throw new IllegalArgumentException('The plan names a job outside the operations folder.')
    }
    pipelineJob(job.path) {
        description('Created by the seed job from the command list. Do not edit by hand.')
        parameters {
            job.parameters.each { parameter ->
                if (parameter.kind == 'choice') {
                    choiceParam(parameter.name, parameter.values, '')
                } else {
                    stringParam(parameter.name, parameter.default, '')
                }
            }
        }
        definition {
            cpsScm {
                scm {
                    git {
                        remote {
                            url(plan.repository)
                        }
                        branch(plan.commit)
                    }
                }
                scriptPath(job.script)
                lightweight(false)
            }
        }
    }
}
