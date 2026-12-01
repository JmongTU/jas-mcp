/*
 * jas-mcp CI/CD : push → pytest → 이미지 → (main) 배포
 * 호스트 포트 없음, jas-back 이 jas-net 안에서 http://jas-mcp:8000 으로 호출
 * 준비 : Multibranch Pipeline, docker 연결
 * Credentials(Secret text) : jas-mcp-database-url(읽기 전용 계정), jas-mcp-token, anthropic-api-key
 */
pipeline {
    agent any

    // push 감지 (webhook 없으면 2분마다 확인)
    triggers {
        pollSCM('H/2 * * * *')
    }

    options {
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '20'))
        timeout(time: 20, unit: 'MINUTES')
    }

    environment {
        IMAGE_NAME     = 'jas-mcp'
        CONTAINER_NAME = 'jas-mcp'
        DOCKER_NETWORK = 'jas-net'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
                script {
                    env.GIT_SHORT = sh(script: 'git rev-parse --short HEAD', returnStdout: true).trim()
                    env.IMAGE_TAG = "${env.BUILD_NUMBER}-${env.GIT_SHORT}"
                }
            }
        }

        stage('Test') {
            steps {
                sh 'docker build --target test -t "$IMAGE_NAME:test-$IMAGE_TAG" .'
            }
            post {
                always {
                    sh 'docker rmi "$IMAGE_NAME:test-$IMAGE_TAG" > /dev/null 2>&1 || true'
                }
            }
        }

        stage('Docker Build') {
            steps {
                sh 'docker build -t "$IMAGE_NAME:$IMAGE_TAG" .'
            }
        }

        stage('Deploy') {
            when {
                anyOf {
                    branch 'main'
                    expression { env.GIT_BRANCH == 'origin/main' || env.GIT_BRANCH == 'main' }
                }
            }
            steps {
                withCredentials([
                    string(credentialsId: 'jas-mcp-database-url', variable: 'DATABASE_URL'),
                    string(credentialsId: 'jas-mcp-token', variable: 'RECOMMEND_API_TOKEN'),
                    string(credentialsId: 'anthropic-api-key', variable: 'ANTHROPIC_API_KEY'),
                ]) {
                    // -e 이름만 : 값이 명령줄 · 로그에 안 남음
                    sh '''
                        docker network inspect "$DOCKER_NETWORK" > /dev/null 2>&1 || docker network create "$DOCKER_NETWORK"
                        docker rm -f "$CONTAINER_NAME" > /dev/null 2>&1 || true
                        docker run -d --name "$CONTAINER_NAME" \
                            --restart unless-stopped \
                            --network "$DOCKER_NETWORK" \
                            -e DATABASE_URL -e RECOMMEND_API_TOKEN -e ANTHROPIC_API_KEY \
                            "$IMAGE_NAME:$IMAGE_TAG"
                    '''
                }
                // 기동 확인 : /health (최대 90초)
                sh '''
                    for i in $(seq 1 30); do
                        st=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CONTAINER_NAME")
                        if [ "$st" = "healthy" ]; then echo "jas-mcp 기동 완료 ($IMAGE_NAME:$IMAGE_TAG)"; exit 0; fi
                        if [ "$st" = "unhealthy" ] || [ "$st" = "exited" ]; then break; fi
                        sleep 3
                    done
                    docker logs --tail 80 "$CONTAINER_NAME"
                    exit 1
                '''
                // 배포 성공한 이미지만 latest
                sh 'docker tag "$IMAGE_NAME:$IMAGE_TAG" "$IMAGE_NAME:latest"'
            }
        }
    }

    post {
        always {
            sh 'docker image prune -f > /dev/null 2>&1 || true'
        }
    }
}
