# PipelineRun에서 Task/Step 리소스(requests/limits) 설정

> 기준 환경: Tekton Pipelines v1.9.2 (`enable-api-fields: beta`), 1.0.0에서도 동일하게 동작 확인
> 작성일: 2026-09-15

## 1. 결론 요약

- PipelineRun의 `spec.taskRunSpecs`로 **Task 단위** 또는 **Step 단위** 리소스를 덮어쓸 수 있다.
- 설정값은 **실제 Pod 컨테이너에는 적용**되지만, **Tekton Dashboard의 Step 상세 / TaskRun `status.taskSpec`에는 표시되지 않는다.** (정상 동작)
- 적용 여부는 반드시 **Pod의 `spec.containers[].resources`** 로 확인한다.

## 2. 설정 방법

### 2.1 Step 단위 (권장)

Task 안에 step이 여러 개일 때 부하가 큰 step에만 정확히 지정할 수 있다.

```yaml
apiVersion: tekton.dev/v1
kind: PipelineRun
spec:
  taskRunSpecs:
  - pipelineTaskName: code-test        # Pipeline에 정의된 task 이름
    stepSpecs:
    - name: mvn-goals                  # Task에 정의된 step 이름 (컨테이너명 step-xxx 에서 step- 제외)
      computeResources:
        requests: {cpu: "1", memory: 2Gi}
        limits: {memory: 4Gi}
```

### 2.2 Task 단위

```yaml
  taskRunSpecs:
  - pipelineTaskName: code-test
    computeResources:
      requests: {cpu: "1", memory: 2Gi}
      limits: {memory: 4Gi}
```

Task 단위는 다음과 같이 분배된다 (실측).

| 항목 | 동작 | 예: requests cpu 200m / mem 256Mi, limit mem 512Mi, step 2개 |
|---|---|---|
| requests | **step 수로 균등 분할** | 각 step 100m / 128Mi |
| limits | **각 step에 동일 적용** | 각 step 512Mi |

→ step이 2개 이상인 Task(maven, sonarqube-scanner, kaniko 등)는 가벼운 보조 step에도 requests가 나뉘므로 Step 단위가 더 정확하다.

## 3. apiVersion별 필드 이름

| 용도 | `tekton.dev/v1beta1` | `tekton.dev/v1` |
|---|---|---|
| step 목록 | `stepOverrides` | `stepSpecs` |
| step 리소스 | `resources` | `computeResources` |
| task 전체 리소스 | `computeResources` | `computeResources` |
| sidecar 목록 | `sidecarOverrides` | `sidecarSpecs` |

## 4. 제약 및 주의사항 (실측 검증 결과)

| 케이스 | 결과 |
|---|---|
| 한 항목에 Task 단위 + Step 단위 동시 지정 | ❌ webhook 거부: `expected exactly one, got both` |
| v1 PipelineRun에 `stepOverrides` 사용 | ❌ kubectl: `strict decoding error: unknown field` |
| v1beta1에 `stepSpecs` 사용 (kubectl) | ❌ `unknown field` 로 거부 |
| **잘못된 필드명을 TriggerTemplate / ArgoCD 등으로 생성** | ⚠️ **경고만 나고 필드가 조용히 삭제됨 → run은 성공, 리소스는 미적용** |
| step 이름 오타 | ❌ TaskRun 실패: `invalid StepOverride: No Step named ...` |
| pipelineTaskName 오타 | ❌ PipelineRun 실패: `InvalidTaskRunSpecs` |
| `enable-api-fields: stable` | ❌ webhook 거부: `requires "enable-api-fields" feature gate to be "alpha" or "beta"` |

기타:
- **Dashboard에서 과거 run을 Rerun** 하면 그 run의 spec을 그대로 복사한다. 설정 추가 이전 run을 rerun하면 리소스가 빠진 채로 실행된다.
- 이미 시작된(또는 pending 이후 생성된) PipelineRun의 spec은 수정 불가 → pending PipelineRun은 삭제 후 재생성해야 한다.
- 설정 전 feature flag 확인:
  ```bash
  kubectl get cm feature-flags -n tekton-pipelines -o jsonpath='{.data.enable-api-fields}'
  ```

## 5. 왜 Dashboard / status에는 리소스가 안 보이나

### 5.1 Tekton 컨트롤러 동작 (v1.9.2 소스 기준)

**Pod 생성 시 — `pkg/pod/pod.go:193`**
```go
steps, err = v1.MergeStepsWithSpecs(steps, taskRun.Spec.StepSpecs)
...
if taskRun.Spec.ComputeResources != nil {
    tasklevel.ApplyTaskLevelComputeResources(steps, taskRun.Spec.ComputeResources)
}
```
`stepSpecs` / task 단위 `computeResources`는 **Pod를 만들 때 step 사본에만 병합**된다.

**상태 기록 — `pkg/reconciler/taskrun/taskrun.go:698`**
```go
tr.Status.TaskSpec = ts
```
`status.taskSpec`에는 **Task 원본 정의**가 저장되고, override는 병합되지 않는다.

### 5.2 Tekton Dashboard 동작 (`getStepDefinition`)

```js
if (taskRun.status?.taskSpec?.steps)     stepDefinitions = taskRun.status.taskSpec.steps;
else if (taskRun.spec?.taskSpec?.steps)  stepDefinitions = taskRun.spec.taskSpec.steps;
else if (task?.spec?.steps)              stepDefinitions = task.spec.steps;
return applyStepTemplate({ step: definition, stepTemplate });
```
Step 상세는 `status.taskSpec`(Task 원본) + `stepTemplate`만 보여주며 **`taskRun.spec.stepSpecs`는 참조하지 않는다.**

### 5.3 위치별 표시 여부

| 확인 위치 | 리소스 표시 |
|---|---|
| Dashboard Step 상세 / TaskRun `status.taskSpec.steps[].computeResources` | ❌ `{}` (Task 원본) |
| PipelineRun `spec.taskRunSpecs` | ✅ |
| TaskRun `spec.stepSpecs` / `spec.computeResources` | ✅ |
| **Pod `spec.containers[].resources`** | ✅ **실제 적용값** |

Dashboard에서도 보이게 하려면 PipelineRun이 아니라 **Task 정의의 step에 직접 `computeResources`** 를 넣어야 한다. (해당 Task를 쓰는 모든 Pipeline에 적용됨)

## 6. 적용 확인 명령

```bash
NS=petclinic-cicd

# TaskRun에 전달된 override
kubectl get taskrun <taskrun> -n $NS -o jsonpath='{.spec.stepSpecs}'

# 실제 Pod 컨테이너 리소스
kubectl get pod <pod> -n $NS \
  -o jsonpath='{range .spec.containers[*]}{.name}{"\t"}{.resources}{"\n"}{end}'

# PipelineRun 전체 Pod 한 번에
kubectl get pod -n $NS -l tekton.dev/pipelineRun=<pipelinerun> -o json \
  | jq -r '.items[] | .metadata.labels["tekton.dev/pipelineTask"] as $t
           | .spec.containers[] | "\($t)\t\(.name)\t\(.resources|tostring)"'
```

## 7. 적용 사례: spring-petclinic 빌드 (`build-maven-spring-boot-image`)

### 7.1 Task별 step 구성

| pipelineTask | Task | steps |
|---|---|---|
| code-fetch / gitops-fetch / cicd-fetch | git-clone | `clone` |
| code-build / code-test / code-artifact | maven | `mvn-settings`, `mvn-goals` |
| code-analysis | sonarqube-scanner | `sonar-properties-create`, `sonar-scan` |
| write-dockerfile | write-file | `write-file` |
| image-build | kaniko | `build-and-push`, `write-url` |
| image-scan | trivy-scanner | `trivy-scan` |
| kustomize-build | kustomize-cli | `kustomize` |
| polaris-audit | polaris-audit | `polaris-audit` |
| cicd-push | git-cli | `git` |
| deploy-trigger (finally) | curl | `curl` |
| cleanup-policy (finally) | inline | `tkn` |

### 7.2 적용값 (Prometheus 30일 실측 최대치 기준)

| task / step | 실측 cpu / mem | requests | limits (memory) |
|---|---|---|---|
| code-build / mvn-goals | 0.29 / 476Mi | 500m / 1Gi | 2Gi |
| code-test / mvn-goals | 0.89 / 1.2Gi | 1 / 2Gi | 4Gi |
| code-analysis / sonar-scan | 0.40 / 642Mi | 500m / 1Gi | 2Gi |
| image-build / build-and-push | 0.07 / 190Mi | 250m / 512Mi | 2Gi |
| image-scan / trivy-scan | 0.15 / 14Mi | 100m / 256Mi | 1Gi |

- CPU limit은 스로틀링 방지를 위해 미설정.
- maven은 `MAVEN_OPTS` 미설정 → memory limit이 생기면 JVM 기본 힙이 limit의 25%로 줄어들므로 limit을 넉넉히 설정 (4Gi → 힙 약 1Gi).
- 수 MiB 수준인 경량 step은 미설정.

### 7.3 적용 위치

- TriggerTemplate `petclinic-cicd/spring-petclinic-dev-build-tt` (resourcetemplates의 PipelineRun)
- pending PipelineRun `petclinic-cicd/spring-petclinic-dev-build-pr` (Dashboard rerun 기준용)
- 원본: `result/innogrid/petclinic-cicd/spring-petclinic/03.add-app-in-organization-spring-petclinic-dev.yaml`

### 7.4 검증 결과

`spring-petclinic-dev-build-pr-vnnf2` 실행 — 14개 task 전부 Succeeded, 위 5개 step Pod에 설정값 반영 확인.
