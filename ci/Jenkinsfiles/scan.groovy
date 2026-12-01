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
library identifier: 'platform-ci-shared-library@v0.0.91'

pipeline {
  agent {
    label 'jenkins-base'
  }
  options {
    timeout(time: 1, unit: 'HOURS')
  }
  environment {
    BRANCH_NAME = 'main'
    BUILD_VERSION = 'main'
    DOCKER_IMAGE_NAME = 'nuxeo/nuxeo-mcp-server'
    DOCKER_IMAGE_FULLNAME = "docker-internal.packages.nuxeo.com/${DOCKER_IMAGE_NAME}"
    DOWNLOAD_DIR = 'target'
    DOWNLOAD_PATTERN = 'grype-*'
    SCAN_WORKFLOW_ID = 'scan.yaml'
  }
  stages {
    stage('Set labels') {
      steps {
        container('base') {
          script {
            nxK8s.setPodLabels()
          }
        }
      }
    }
    stage('Scan latest build') {
      steps {
        container('base') {
          script {
            echo """
            ----------------------------------------------------
            Scan Docker image for latest build: ${BUILD_VERSION}
            Docker image: ${DOCKER_IMAGE_FULLNAME}:${BUILD_VERSION}
            ----------------------------------------------------
            """.stripIndent()
            nxGitHub.runAndWatchWorkflow(
              workflowId: SCAN_WORKFLOW_ID,
              branch: BRANCH_NAME,
              rawFields: [
                'image-name': DOCKER_IMAGE_NAME,
                version: BUILD_VERSION,
              ],
              exitStatus: false,
              artifactDownload: [
                dir: DOWNLOAD_DIR,
                pattern: DOWNLOAD_PATTERN,
              ],
            )
          }
        }
      }
      post {
        always {
          archiveArtifacts(
            allowEmptyArchive: true,
            artifacts: "${DOWNLOAD_DIR}/${DOWNLOAD_PATTERN}/${DOWNLOAD_PATTERN}-${BUILD_VERSION}.json"
          )
        }
      }
    }
  }
  post {
    always {
      script {
        currentBuild.description = "Scan ${BUILD_VERSION}"
      }
    }
    unsuccessful {
      script {
        nxTeams.error(
          subtitle: null,
          message: "Failed to scan ${nxUtils.getRepositoryName()} on the latest build (${BUILD_VERSION})",
          changes: true,
          culprits: true,
        )
      }
    }
  }
}
