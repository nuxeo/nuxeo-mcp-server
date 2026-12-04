/*
 * (C) Copyright 2026 Nuxeo (http://nuxeo.com/) and others.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * Contributors:
 *     Antoine Taillefer <antoine.taillefer@hyland.com>
 */
import java.time.LocalDate
import java.time.format.DateTimeFormatter

library identifier: 'platform-ci-shared-library@v0.0.93'

String getDockerTagFromCommit(String commit) {
  return "sha-${commit.take(7)}"
}

boolean imageExists(String image) {
  // skopeo exits 2 only for a missing image: other failures (auth, network) must not read as absent.
  def status = sh(returnStatus: true, script: "skopeo inspect --raw docker://${image} > /dev/null")
  if (status != 0 && status != 2) {
    error "Cannot inspect ${image}: skopeo exited with ${status}"
  }
  return status == 0
}

pipeline {
  agent {
    label 'jenkins-base'
  }
  options {
    timeout(time: 1, unit: 'HOURS')
  }
  environment {
    BRANCH_NAME = 'main'
    DOCKER_IMAGE_NAME = 'nuxeo/nuxeo-mcp-server'
    INTERNAL_REGISTRY = 'docker-internal.packages.nuxeo.com'
    JIRA_MOVING_VERSION = 'mcp-server-next'
    JIRA_PROJECT = 'NXP'
    VERSION = "${params.VERSION}"
    JIRA_RELEASED_VERSION = "mcp-server-${VERSION}"
  }
  stages {
    stage('Set labels') {
      steps {
        container('base') {
          script {
            nxK8s.setPodLabels(branch: BRANCH_NAME)
          }
        }
      }
    }
    stage('Tag') {
      steps {
        container('base') {
          script {
            if (!(VERSION ==~ /^\d{4}\.\d+\.\d+$/)) {
              error "VERSION must be YEAR.MINOR.PATCH, e.g. 2026.0.0, got: '${VERSION}'"
            }
            echo "VERSION = ${VERSION}"

            if (nxGit.getTags(filter: "v${VERSION}*").contains("v${VERSION}")) {
              error "Tag v${VERSION} already exists: ${VERSION} has already been released"
            }

            sh "git checkout ${BRANCH_NAME}"
            env.RELEASE_COMMIT = sh(returnStdout: true, script: 'git rev-parse HEAD').trim()
            echo "RELEASE_COMMIT = ${RELEASE_COMMIT}"
            // Pushed in the Release stage, so a failed check or promotion leaves no tag on GitHub.
            // Created now because the blocker check below reads the Git change log up to v${VERSION}.
            sh "git tag -a v${VERSION} -m 'Release ${VERSION}'"
          }
        }
      }
    }
    stage('Check blocker issues') {
      steps {
        container('base') {
          script {
            def blockerIssueCheck = nxProject.checkBlockerJiraIssues()
            if (blockerIssueCheck) {
              env.TEAMS_NOTIFICATION_MESSAGE = blockerIssueCheck.message
              error 'Found some unresolved or uncommitted blocker issues'
            }
          }
        }
      }
    }
    stage('Promote Docker image') {
      when {
        expression { !nxUtils.isDryRun() }
      }
      steps {
        container('base') {
          script {
            def buildImage = "${INTERNAL_REGISTRY}/${DOCKER_IMAGE_NAME}:${getDockerTagFromCommit(RELEASE_COMMIT)}"
            if (!imageExists(buildImage)) {
              error "No image ${buildImage}: the ${BRANCH_NAME} build of ${RELEASE_COMMIT} did not succeed"
            }
            def releaseImage = "${PUBLIC_DOCKER_REGISTRY}/${DOCKER_IMAGE_NAME}"
            if (imageExists("${releaseImage}:${VERSION}")) {
              error "${releaseImage}:${VERSION} already exists: ${VERSION} has already been released"
            }
            def (year, minor) = VERSION.tokenize('.')
            echo """
            ----------------------------------------
            Promote ${buildImage}
            to ${releaseImage}:${VERSION}, ${year}.${minor}, ${year}, latest
            ----------------------------------------""".stripIndent()
            nxDocker.copy(from: buildImage, tos: [
              "${releaseImage}:${VERSION}", // e.g. 2026.0.0
              "${releaseImage}:${year}.${minor}", // e.g. 2026.0
              "${releaseImage}:${year}", // e.g. 2026
              "${releaseImage}:latest",
            ], options: '--all --preserve-digests')
          }
        }
      }
    }
    stage('Release') {
      steps {
        container('base') {
          script {
            nxGit.push(reference: "v${VERSION}")
            // The library would guess v<VERSION - 1>, wrong after patch releases and across years.
            def previousTag = sh(
              returnStdout: true,
              script: "git describe --tags --abbrev=0 --match 'v[0-9]*' v${VERSION}^ 2>/dev/null || true"
            ).trim()
            nxProject.release(
              jql: "project = ${JIRA_PROJECT} and fixVersion = ${JIRA_MOVING_VERSION}",
              previousVersion: previousTag ? previousTag - 'v' : null,
              newJiraVersion: [
                project: JIRA_PROJECT,
                name: JIRA_RELEASED_VERSION,
                description: "Nuxeo MCP Server ${VERSION}",
                releaseDate: LocalDate.now().format(DateTimeFormatter.ISO_LOCAL_DATE),
                released: true,
              ],
              jiraMovingVersionName: JIRA_MOVING_VERSION,
            )
          }
        }
      }
    }
  }
  post {
    always {
      script {
        nxUtils.setReleaseDescription()
        nxUtils.notifyReleaseStatusIfNecessary(details: env.TEAMS_NOTIFICATION_MESSAGE)
      }
    }
  }
}
