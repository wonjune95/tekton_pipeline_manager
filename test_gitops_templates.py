"""GitOps 템플릿(04) + 메뉴 4 연동 + 메뉴 1~3 yaml(01·02·03) 검증.

    python3 test_gitops_templates.py

프레임워크 없이 assert 로만 돌린다. kubectl 이 있으면 kustomize build 까지 확인하고,
없으면 그 항목만 건너뛴다.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import yaml
from jinja2 import ChainableUndefined, Environment, FileSystemLoader

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

ROOT = './04.gitea-source'
TOML = './00.reset/tekton_init.toml'
MENU4 = './menu/menu4_add_gitops.py'
ENVS = ('dev', 'stg', 'prod')

_failed = []


def check(name):
    """테스트 데코레이터. 실패해도 나머지를 계속 돌린다."""
    def deco(fn):
        try:
            fn()
        except AssertionError as e:
            _failed.append((name, str(e) or 'assert 실패'))
            print(f'  \033[91mFAIL\033[0m {name}\n        {e}')
        except Exception as e:
            _failed.append((name, f'{type(e).__name__}: {e}'))
            print(f'  \033[91mERR \033[0m {name}\n        {type(e).__name__}: {e}')
        else:
            print(f'  \033[92mok  \033[0m {name}')
        return fn
    return deco


def base_data(**over):
    """실제 toml 값 + 렌더에 필요한 앱/조직명."""
    with open(TOML, 'rb') as f:
        d = dict(tomllib.load(f))
    d.update(application_name='sample-app', organization_name='sample')
    d.update(over)
    return d


def render(rel, data):
    j2 = Environment(loader=FileSystemLoader(ROOT), autoescape=False)
    return [d for d in yaml.safe_load_all(j2.get_template(rel).render(data)) if d]


def templates():
    return sorted(d for d in os.listdir(ROOT)
                  if d.startswith('sample-') and d.endswith('-gitops'))


MENU_DIRS = ('01.init', '02-1.add-storage-in-organization',
             '02-2.add-organization', '03.add-app-in-organization')


def menu_yamls():
    return sorted(p for d in MENU_DIRS for p in glob.glob(f'{d}/**/*.yaml', recursive=True))


def render_menu_yaml(p):
    """메뉴 1~3 템플릿. 실행 시 사용자 선택으로 들어오는 키는 비어도 통과시킨다."""
    j2 = Environment(loader=FileSystemLoader('.'), undefined=ChainableUndefined, autoescape=False)
    return j2.get_template(p).render(base_data())


def assert_no_dup_keys(node, where):
    """YAML 중복 키는 조용히 뒤 값이 이긴다. 전 계층 검사."""
    if isinstance(node, yaml.MappingNode):
        seen = {}
        for k, v in node.value:
            assert k.value not in seen, \
                f'{where}: 중복 키 {k.value!r} ({seen[k.value]}행, {k.start_mark.line + 1}행)'
            seen[k.value] = k.start_mark.line + 1
            assert_no_dup_keys(v, where)
    elif isinstance(node, yaml.SequenceNode):
        for v in node.value:
            assert_no_dup_keys(v, where)


def kinds(docs):
    return [d['kind'] for d in docs]


# ── 1. 설정 파일 ────────────────────────────────────────
@check('tekton_init.toml 파싱 및 istio 키 존재')
def _():
    d = base_data()
    for e in ENVS:
        k = f'{e}_egress_hosts'
        assert k in d, f'{k} 없음'
        assert isinstance(d[k], list) and d[k], f'{k} 는 비어있지 않은 배열이어야 함: {d[k]!r}'
        for e2 in ('frontend', 'backend'):
            assert f'{e}_{e2}_domain_name' in d


# ── 2. 전체 템플릿 렌더 ─────────────────────────────────
@check('템플릿 10종 × 환경 3개 모두 유효한 YAML 로 렌더')
def _():
    tops = templates()
    assert len(tops) == 10, f'템플릿 개수 {len(tops)}: {tops}'
    data = base_data()
    for top in tops:
        for root, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for fn in files:
                rel = os.path.relpath(os.path.join(root, fn), ROOT)
                docs = render(rel, data)
                for d in docs:
                    assert 'kind' in d, f'{rel}: kind 없음'
                    if d['kind'] != 'Kustomization':
                        assert 'metadata' in d, f'{rel}: metadata 없음'


# ── 3. kustomize build ──────────────────────────────────
@check('kustomize build 30/30 (템플릿 10종 × 환경 3개)')
def _():
    if not shutil.which('kubectl'):
        print('        (kubectl 없음 — 건너뜀)')
        return
    data = base_data()
    j2 = Environment(loader=FileSystemLoader(ROOT), autoescape=False)
    with tempfile.TemporaryDirectory() as out:
        for top in templates():
            for root, _dirs, files in os.walk(os.path.join(ROOT, top)):
                for fn in files:
                    rel = os.path.relpath(os.path.join(root, fn), ROOT)
                    dst = os.path.join(out, rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    with open(dst, 'w') as f:
                        f.write(j2.get_template(rel).render(data))
        for top in templates():
            for env in ENVS:
                p = os.path.join(out, top, 'overlays', env)
                r = subprocess.run(['kubectl', 'kustomize', p],
                                   capture_output=True, text=True)
                assert r.returncode == 0, f'{top}/{env}: {r.stderr.strip()[:200]}'


# ── 4. 프론트 istio ─────────────────────────────────────
@check('frontend-istio: Gateway 80/HTTP + VS + DR, TLS 없음')
def _():
    for env in ENVS:
        docs = render(f'sample-frontend-istio-gitops/overlays/{env}/istio.yaml', base_data())
        assert kinds(docs) == ['Gateway', 'VirtualService', 'DestinationRule'], kinds(docs)
        gw, vs, dr = docs
        srv = gw['spec']['servers'][0]
        assert gw['spec']['selector'] == {'istio': 'ingressgateway'}
        assert srv['port'] == {'number': 80, 'name': 'http', 'protocol': 'HTTP'}, srv['port']
        assert 'tls' not in srv, 'TLS 설정이 남아있음'
        assert vs['spec']['http'][0]['route'][0]['destination'] == {
            'host': 'sample-app-svc', 'port': {'number': 80}}
        assert dr['spec']['trafficPolicy']['loadBalancer']['consistentHash']['httpCookie']['name'] == 'route'


# ── 5. 백엔드 istio: 인그레스 + 이그레스 ────────────────
@check('backend-istio: 인그레스 3종 + 이그레스 4종 생성')
def _():
    for env in ENVS:
        docs = render(f'sample-backend-istio-gitops/overlays/{env}/istio.yaml', base_data())
        assert kinds(docs) == ['Gateway', 'VirtualService', 'DestinationRule',
                               'ServiceEntry', 'Gateway', 'DestinationRule',
                               'VirtualService'], kinds(docs)
        gw, vs = docs[0], docs[1]
        assert gw['spec']['servers'][0]['port']['number'] == 80
        assert vs['spec']['http'][0]['route'][0]['destination']['port']['number'] == 8080


@check('backend-istio egress: 호스트 개수만큼 라우팅, 전부 평문 HTTP')
def _():
    hosts = ['api.example.com', 'obs.example.com', 'files.example.com']
    for env in ENVS:
        data = base_data(**{f'{e}_egress_hosts': hosts for e in ENVS})
        se, egw, edr, evs = render(
            f'sample-backend-istio-gitops/overlays/{env}/istio.yaml', data)[3:]
        assert se['spec']['hosts'] == hosts
        assert se['spec']['location'] == 'MESH_EXTERNAL'
        assert se['spec']['ports'][0] == {'number': 80, 'name': 'http', 'protocol': 'HTTP'}
        assert egw['spec']['selector'] == {'istio': 'egressgateway'}
        assert egw['spec']['servers'][0]['port']['protocol'] == 'HTTP'
        assert egw['spec']['servers'][0]['hosts'] == hosts
        assert edr['spec']['host'] == 'istio-egressgateway.istio-system.svc.cluster.local'
        assert edr['spec']['subsets'] == [{'name': 'external'}]
        assert evs['spec']['gateways'] == ['mesh', 'sample-app-egress-gw']
        rules = evs['spec']['http']
        assert len(rules) == 1 + len(hosts), f'라우팅 {len(rules)}개'
        # 1단계: mesh -> egress gateway
        assert rules[0]['match'][0]['gateways'] == ['mesh']
        assert rules[0]['route'][0]['destination']['host'].startswith('istio-egressgateway.')
        # 2단계: egress gateway -> 외부, Host 헤더로 대상 구분
        for h, r in zip(hosts, rules[1:]):
            assert r['match'][0]['gateways'] == ['sample-app-egress-gw']
            assert r['match'][0]['authority']['exact'] == h
            assert r['route'][0]['destination'] == {'host': h, 'port': {'number': 80}}


@check('backend-istio: egress 키가 없는 구 init_result.json 에서도 렌더 성공')
def _():
    data = base_data()
    for e in ENVS:
        data.pop(f'{e}_egress_hosts', None)
    for env in ENVS:
        docs = render(f'sample-backend-istio-gitops/overlays/{env}/istio.yaml', data)
        assert kinds(docs) == ['Gateway', 'VirtualService', 'DestinationRule'], kinds(docs)


# ── 6. istio 템플릿에 남으면 안 되는 것 ─────────────────
@check('istio 템플릿에 Ingress / TLS 잔재 없음')
def _():
    bad = re.compile(r'kind:\s*Ingress|ingressClassName|networking\.k8s\.io|'
                     r'credentialName|secret-tls|protocol:\s*(TLS|HTTPS)')
    for top in ('sample-frontend-istio-gitops', 'sample-backend-istio-gitops'):
        for root, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for fn in files:
                p = os.path.join(root, fn)
                with open(p, encoding='utf-8') as f:
                    for i, line in enumerate(f, 1):
                        if line.lstrip().startswith('#'):
                            continue
                        assert not bad.search(line), f'{p}:{i} {line.strip()}'


# ── 7. HPA ──────────────────────────────────────────────
@check('HPA scaleTargetRef 가 실제 존재하는 워크로드를 가리킴')
def _():
    for top in templates():
        for env in ENVS:
            hpa = os.path.join(ROOT, top, 'overlays', env, 'hpa.yaml')
            if not os.path.exists(hpa):
                continue
            doc = render(os.path.relpath(hpa, ROOT), base_data())[0]
            ref = doc['spec']['scaleTargetRef']
            has_rollout = os.path.exists(os.path.join(ROOT, top, 'overlays', env, 'rollout.yaml'))
            want = ('argoproj.io/v1alpha1', 'Rollout') if has_rollout else ('apps/v1', 'Deployment')
            assert (ref['apiVersion'], ref['kind']) == want, \
                f'{top}/{env}: rollout.yaml {"있음" if has_rollout else "없음"} 인데 {ref}'


@check('HPA 에 autoscaling/v1 전용 필드 없음')
def _():
    for top in templates():
        for env in ENVS:
            hpa = os.path.join(ROOT, top, 'overlays', env, 'hpa.yaml')
            if not os.path.exists(hpa):
                continue
            doc = render(os.path.relpath(hpa, ROOT), base_data())[0]
            assert doc['apiVersion'] == 'autoscaling/v2', doc['apiVersion']
            assert 'targetCPUUtilizationPercentage' not in doc['spec'], f'{top}/{env}'
            assert doc['spec']['metrics'], f'{top}/{env}: metrics 없음'


# ── 8. 메뉴 4 연동 ──────────────────────────────────────
@check('메뉴 4: 선택 번호 ↔ 템플릿 폴더 매핑 일치')
def _():
    full = open(MENU4, encoding='utf-8').read()
    src = full[full.index('def choice_gitops'):full.index('def create_registry')]
    sl = re.search(r'selection_list = \[(.*?)\n    \]', src, re.S).group(1)
    items = [m.group(1) for m in re.finditer(r"'([^']*)',", sl)]
    keys = [(k, n) for k, n in
            re.findall(r"\{'key':\s*'(\d+)',\s*'name':\s*'(\w+)'", src) if k != '0']
    nums = [int(k) for k, _ in keys]
    assert nums == list(range(1, len(items))), f'메뉴 번호 {nums}'
    for k, name in keys:
        want = items[int(k)]
        assert want.startswith(name.lower()), f'{k}번 {name} -> {want}'
        assert os.path.isdir(os.path.join(ROOT, f'sample-{want}-gitops')), \
            f'{k}번 {want}: 템플릿 폴더 없음'
    assert 'if int(choice) == 0:' in src, '뒤로가기가 0 이 아님'
    assert re.search(r"\{'key':\s*'0',\s*'name':\s*'뒤로가기'", src), '뒤로가기 항목 없음'


@check('메뉴 4: init_result.json 에 없는 toml 키를 보충')
def _():
    src = open(MENU4, encoding='utf-8').read()
    assert 'setdefault' in src and 'tekton_init.toml' in src, '보충 로직 없음'
    found = [j for j in
             (os.path.join(r, f) for r, _d, fs in os.walk('result') for f in fs)
             if j.endswith('-init_result.json')] if os.path.isdir('result') else []
    if not found:
        print('        (init_result.json 없음 — 실제 병합 검증 건너뜀)')
        return
    data = json.load(open(found[0]))
    with open(TOML, 'rb') as f:
        for k, v in tomllib.load(f).items():
            data.setdefault(k, v)
    data.update(application_name='sample-app', organization_name='sample')
    for env in ENVS:
        docs = render(f'sample-backend-istio-gitops/overlays/{env}/istio.yaml', data)
        assert 'ServiceEntry' in kinds(docs), f'{env}: 보충 후에도 egress 없음'


# ── 9. 네임스페이스 사이드카 주입 라벨 ──────────────────
@check('클러스터 yaml 12개에 istio-injection 라벨')
def _():
    dirs = ['01.init', '02-1.add-storage-in-organization']
    n = 0
    for d in dirs:
        for fn in sorted(os.listdir(d)):
            if not fn.endswith('-cluster.yaml'):
                continue
            docs = [x for x in yaml.safe_load_all(
                open(os.path.join(d, fn), encoding='utf-8').read()
                .replace('{{', 'X').replace('}}', 'X')) if x]
            ns = [x for x in docs if x.get('kind') == 'Namespace']
            assert ns, f'{d}/{fn}: Namespace 없음'
            for x in ns:
                labels = x['metadata'].get('labels') or {}
                assert labels.get('istio-injection') == 'enabled', f'{d}/{fn}'
            n += 1
    assert n == 12, f'클러스터 yaml {n}개 (12개 기대)'


# ── 10. ingress 도메인 tier/환경 일치 ───────────────────
@check('ingress host 가 템플릿 tier·환경에 맞는 도메인 키를 씀')
def _():
    for top in templates():
        tier = 'frontend' if top.startswith('sample-frontend-') else 'backend'
        for env in ENVS:
            p = os.path.join(ROOT, top, 'overlays', env, 'ingress.yaml')
            if not os.path.exists(p):
                continue
            found = set(re.findall(r'\{\{(dev|stg|prod)_(frontend|backend)_domain_name\}\}',
                                   open(p, encoding='utf-8').read()))
            assert found, f'{top}/{env}/ingress.yaml: 도메인 키 없음'
            for e, t in found:
                assert (e, t) == (env, tier), \
                    f'{top}/{env}/ingress.yaml: {e}_{t}_domain_name -> {env}_{tier}_domain_name 이어야 함'


# ── 11. 리소스 이름 교차 참조 ───────────────────────────
@check('ingress 백엔드 / rollout 서비스·stableIngress 가 실제 리소스를 가리킴')
def _():
    data = base_data()
    for top in templates():
        svc = {d['metadata']['name'] for d in render(f'{top}/base/manifest.yaml', data)
               if d['kind'] == 'Service'}
        for env in ENVS:
            ings = {}
            rel = f'{top}/overlays/{env}/ingress.yaml'
            if os.path.exists(os.path.join(ROOT, rel)):
                for d in render(rel, data):
                    ings[d['metadata']['name']] = d
                    for rule in d['spec']['rules']:
                        for path in rule['http']['paths']:
                            n = path['backend']['service']['name']
                            assert n in svc, f'{rel}: 백엔드 {n} 없음 (실제 Service {sorted(svc)})'
            rel = f'{top}/overlays/{env}/rollout.yaml'
            if not os.path.exists(os.path.join(ROOT, rel)):
                continue
            st = render(rel, data)[0]['spec']['strategy']
            assert len(st) == 1, f'{rel}: strategy 가 {list(st)}'
            kind = next(iter(st))
            assert kind == ('blueGreen' if 'bluegreen' in top else 'canary'), \
                f'{rel}: {top} 인데 strategy {kind}'
            for k in ('activeService', 'previewService', 'stableService', 'canaryService'):
                if k in st[kind]:
                    assert st[kind][k] in svc, \
                        f'{rel}: {k}={st[kind][k]} 없음 (실제 Service {sorted(svc)})'
            nginx = (st[kind].get('trafficRouting') or {}).get('nginx')
            if nginx:
                assert nginx['stableIngress'] in ings, \
                    f'{rel}: stableIngress={nginx["stableIngress"]} 없음 (실제 Ingress {sorted(ings)})'


# ── 12. kustomization 중복 키 ───────────────────────────
@check('kustomization.yaml 에 중복 키 없음 (뒤 값이 앞을 조용히 덮어씀)')
def _():
    for top in templates():
        for root, _dirs, files in os.walk(os.path.join(ROOT, top)):
            if 'kustomization.yaml' not in files:
                continue
            p = os.path.join(root, 'kustomization.yaml')
            text = open(p, encoding='utf-8').read().replace('{{', 'X').replace('}}', 'X')
            assert_no_dup_keys(yaml.compose(text), p)


# ── 13. tier 별 워크로드 형태 ───────────────────────────
@check('frontend=nginx /, backend=actuator 프로브 형태 유지')
def _():
    want = {'frontend': (8080, '/'), 'backend': (8080, '/actuator/health/liveness')}
    for top in templates():
        tier = 'frontend' if top.startswith('sample-frontend-') else 'backend'
        port, probe = want[tier]
        docs = render(f'{top}/base/manifest.yaml', base_data())
        c = [d for d in docs if d['kind'] == 'Deployment'][0]['spec']['template']['spec']['containers'][0]
        assert c['ports'][0]['containerPort'] == port, f'{top}: 포트 {c["ports"][0]["containerPort"]}'
        assert c['livenessProbe']['httpGet']['path'] == probe, \
            f'{top}: 프로브 {c["livenessProbe"]["httpGet"]["path"]}'
        # Service port 는 LB 리스너 포트라 자유, targetPort 가 컨테이너를 맞춰야 한다
        for s in (d for d in docs if d['kind'] == 'Service'):
            tp = s['spec']['ports'][0].get('targetPort')
            assert tp in (port, c['ports'][0].get('name')), \
                f'{top}/{s["metadata"]["name"]}: targetPort {tp!r} != 컨테이너 {port}'


# ── 14. 만든 ConfigMap 을 마운트하는지 ──────────────────
@check('만든 ConfigMap 을 워크로드가 마운트 (backend -cm 은 명시적 예외)')
def _():
    # backend 의 {{app}}-cm 은 마운트하면 jar 내장 설정을 덮어써서 보류.
    # 예외로 두는 대신 configmap.yaml 머리에 주석으로 명시해 둔다.
    exempt = {'sample-app-cm'}
    for top in templates():
        for env in ENVS:
            f = os.path.join(ROOT, top, 'overlays', env, 'configmap.yaml')
            names = {d['metadata']['name'] for d in render(os.path.relpath(f, ROOT), base_data())}
            if names & exempt:
                assert open(f, encoding='utf-8').read().startswith('# 주의:'), \
                    f'{f}: 마운트 안 되는 ConfigMap 인데 안내 주석 없음'
        dp = [d for d in render(f'{top}/base/manifest.yaml', base_data())
              if d['kind'] == 'Deployment'][0]
        mounted = {v['configMap']['name']
                   for v in dp['spec']['template']['spec']['volumes'] if v.get('configMap')}
        made = {d['metadata']['name'] for env in ENVS
                for d in render(f'{top}/overlays/{env}/configmap.yaml', base_data())}
        assert made - mounted <= exempt, \
            f'{top}: {sorted(made - mounted - exempt)} 생성되지만 마운트 안 됨'


# ── 15. frontend TLS 는 배포 전략과 무관하게 동일 ───────
@check('frontend ingress 에 TLS, backend ingress 에는 없음')
def _():
    for top in templates():
        for env in ENVS:
            rel = f'{top}/overlays/{env}/ingress.yaml'
            if not os.path.exists(os.path.join(ROOT, rel)):
                continue
            doc = render(rel, base_data())[0]
            tls = doc['spec'].get('tls')
            if top.startswith('sample-frontend-'):
                assert tls and tls[0].get('secretName'), f'{rel}: TLS 블록 없음'
                assert tls[0]['hosts'] == [r['host'] for r in doc['spec']['rules']], \
                    f'{rel}: TLS host 가 rules host 와 다름'
            else:
                assert not tls, f'{rel}: backend 인데 TLS 생김'


# ── 16. HPA 배치 정책 ───────────────────────────────────
@check('HPA 는 prod 에만 존재')
def _():
    for top in templates():
        for env in ENVS:
            p = os.path.join(ROOT, top, 'overlays', env, 'hpa.yaml')
            assert os.path.exists(p) == (env == 'prod'), \
                f'{top}/{env}: hpa.yaml {"있음" if os.path.exists(p) else "없음"}'


# ── 17. PVC 참조 유효성 ─────────────────────────────────
@check('라이브 PVC 참조가 정의된 PVC 를 가리킴 (없으면 파드 Pending)')
def _():
    for top in templates():
        docs = render(f'{top}/base/manifest.yaml', base_data())
        have = {d['metadata']['name'] for d in docs if d['kind'] == 'PersistentVolumeClaim'}
        for w in (d for d in docs if d['kind'] in ('Deployment', 'Rollout')):
            spec = w['spec'].get('template', {}).get('spec')
            if not spec:
                continue
            for v in spec.get('volumes', []):
                if v.get('persistentVolumeClaim'):
                    n = v['persistentVolumeClaim']['claimName']
                    assert n in have, \
                        f'{top}: {n} 참조하지만 정의 없음 (정의된 PVC {sorted(have) or "없음"})'


# ── 18. 템플릿에 남의 환경값 금지 ───────────────────────
@check('템플릿에 실제 IP / 환경 하드코딩 없음')
def _():
    bad = re.compile(r'(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])|LB-int-(?:dev|stg|prod)')
    for top in templates():
        for root, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for fn in files:
                p = os.path.join(root, fn)
                for i, line in enumerate(open(p, encoding='utf-8'), 1):
                    m = bad.search(line)
                    assert not m, f'{p}:{i} {m.group(0)!r} -> {line.strip()}'


# ── 19. podAntiAffinity selector ────────────────────────
@check('podAntiAffinity selector 가 commonLabels 와 일치 (안 맞으면 조용히 무효)')
def _():
    for top in templates():
        for env in ENVS:
            p = os.path.join(ROOT, top, 'overlays', env, 'kustomization.yaml')
            k = yaml.safe_load(open(p, encoding='utf-8').read()
                               .replace('{{', 'X').replace('}}', 'X'))
            common = k.get('commonLabels') or {}
            assert common, f'{top}/{env}: commonLabels 없음'
            for item in k.get('patches') or []:
                doc = yaml.safe_load(item['patch'])
                aff = ((doc.get('spec') or {}).get('template') or {}).get('spec', {}).get('affinity')
                if not aff:
                    continue
                for term in aff['podAntiAffinity']['preferredDuringSchedulingIgnoredDuringExecution']:
                    sel = term['podAffinityTerm']['labelSelector']['matchLabels']
                    assert sel.items() <= common.items(), \
                        f'{top}/{env}: antiAffinity {sel} != commonLabels {common}'


# ── 20. 메뉴 1~3 yaml 건전성 ────────────────────────────
@check('01.init / 02 / 03 yaml 전부 렌더 + 파싱, 중복 키 없음')
def _():
    n = 0
    for p in menu_yamls():
        txt = render_menu_yaml(p)
        for node in yaml.compose_all(txt):
            if node is not None:
                assert_no_dup_keys(node, p)
        list(yaml.safe_load_all(txt))
        n += 1
    assert n >= 100, f'검사한 yaml {n}개 (100개 이상 기대)'


# ── 21. Tekton Pipeline <-> Task 계약 ───────────────────
def task_ref_name(ref):
    """taskRef 는 name 직접 지정 또는 cluster resolver 의 params.name 으로 온다."""
    if ref.get('name'):
        return ref['name']
    if ref.get('resolver') == 'cluster':
        return {x['name']: x['value'] for x in ref.get('params', [])}.get('name')
    return None


@check('Tekton Pipeline 의 taskRef / param / workspace 가 Task 선언과 일치')
def _():
    tasks, pipelines = {}, {}
    for p in menu_yamls():
        for d in yaml.safe_load_all(render_menu_yaml(p)):
            if not isinstance(d, dict):
                continue
            if d.get('kind') == 'Task':
                tasks[d['metadata']['name']] = d['spec']
            elif d.get('kind') == 'Pipeline':
                pipelines[d['metadata']['name']] = (p, d['spec'])
    assert tasks and pipelines, f'Task {len(tasks)} / Pipeline {len(pipelines)}'
    checked = 0
    for name, (p, spec) in sorted(pipelines.items()):
        for t in spec.get('tasks', []) + (spec.get('finally') or []):
            ref = task_ref_name(t.get('taskRef') or {})
            if ref is None:
                continue            # taskSpec 인라인 정의
            assert ref in tasks, f'{p}: Pipeline {name} -> taskRef {ref!r} 인 Task 없음'
            ts = tasks[ref]
            # matrix.params 도 전달이다 (Tekton 이 그 값으로 팬아웃)
            passed = {x['name'] for x in t.get('params', [])}
            passed |= {x['name'] for x in ((t.get('matrix') or {}).get('params') or [])}
            for inc in ((t.get('matrix') or {}).get('include') or []):
                passed |= {x['name'] for x in inc.get('params', [])}
            declared = {x['name'] for x in ts.get('params', [])}
            assert passed <= declared, \
                f'{p}: {name}/{t["name"]} -> Task {ref} 가 선언 안 한 param {sorted(passed - declared)}'
            need = {x['name'] for x in ts.get('params', []) if 'default' not in x}
            assert need <= passed, \
                f'{p}: {name}/{t["name"]} -> Task {ref} 필수 param 누락 {sorted(need - passed)}'
            ws = {x['name'] for x in ts.get('workspaces', []) if not x.get('optional')}
            got = {x['name'] for x in t.get('workspaces', [])}
            assert ws <= got, \
                f'{p}: {name}/{t["name"]} -> Task {ref} 필수 workspace 누락 {sorted(ws - got)}'
            checked += 1
    # 통과하지만 아무것도 검증 안 하는 상태를 막는다 (resolver 형식 놓쳐서 전수 스킵됐던 적 있음)
    assert checked >= 100, f'실제로 검증한 taskRef {checked}개 (100개 이상 기대)'


# ── 메뉴 3 연동 ─────────────────────────────────────────
MENU3 = './menu/menu3_add_pipeline_runner.py'
APPDIR = './03.add-app-in-organization'


@check('메뉴 3: 선택 번호 ↔ 앱 템플릿 폴더 1:1 매핑')
def _():
    full = open(MENU3, encoding='utf-8').read()
    src = full[full.index('def choice_pipeline'):full.index('def generate_pipeline_run_yaml')]
    items = re.findall(r"'([^']*)'", re.search(r'selection_list = \[(.*?)\]', src, re.S).group(1))
    keys = [k for k, _ in re.findall(r"\{'key': '(\d+)', 'name': '(\w+)'", src) if k != '0']
    assert [int(k) for k in keys] == list(range(1, len(items))), f'메뉴 번호 {keys}'
    dirs = sorted(d for d in os.listdir(APPDIR) if os.path.isdir(os.path.join(APPDIR, d)))
    # generate_pipeline_run_yaml 이 선택값을 경로 부분문자열로 찾으므로 1:1 이어야 한다
    for sel in items[1:]:
        hit = [d for d in dirs if sel in d]
        assert len(hit) == 1, f'{sel!r}: 매칭 폴더 {hit}'
    orphan = [d for d in dirs if not any(s in d for s in items[1:])]
    assert not orphan, f'메뉴에서 고를 수 없는 템플릿 폴더 {orphan}'
    assert re.search(r"\{'key': '0', 'name': '뒤로가기'", src), '뒤로가기 항목 없음'


@check('메뉴 3: build-pr 과 build-tt 가 같은 파이프라인을 가리킴')
def _():
    def ref(doc_spec):
        r = doc_spec.get('pipelineRef') or {}
        return task_ref_name(r)
    for d in sorted(os.listdir(APPDIR)):
        if not os.path.isdir(os.path.join(APPDIR, d)):
            continue
        got = {}
        for fn, key in (('build-pr.yaml', 'pr'), ('build-tt.yaml', 'tt')):
            p = os.path.join(APPDIR, d, fn)
            if not os.path.exists(p):
                continue
            for doc in yaml.safe_load_all(render_menu_yaml(os.path.relpath(p, '.'))):
                if not isinstance(doc, dict):
                    continue
                if doc.get('kind') == 'PipelineRun':
                    got[key] = ref(doc['spec'])
                elif doc.get('kind') == 'TriggerTemplate':
                    for rt in doc['spec'].get('resourcetemplates', []):
                        if rt.get('kind') == 'PipelineRun':
                            got[key] = ref(rt['spec'])
        if len(got) == 2:
            assert got['pr'] == got['tt'], \
                f'{d}: build-pr -> {got["pr"]}, build-tt -> {got["tt"]} (웹훅이 다른 파이프라인을 돌린다)'


# ── 앱 템플릿 PipelineRun <-> 카탈로그 Pipeline 계약 ────
@check('앱 템플릿 PipelineRun 이 파이프라인 계약을 만족 (code-branch 는 알려진 예외)')
def _():
    # code-branch: 선언하는 파이프라인 0개, 쓰는 곳 0건. 체크아웃은 code-revision 이 한다.
    # webhook -> tt -> PipelineRun 배선만 살아있는 값이라 두되, 새 미선언 param 은 막는다.
    exempt = {'code-branch'}
    pipes = {}
    for p in sorted(glob.glob('01.init/tekton-catalog/pipelines/*.yaml')):
        for d in yaml.safe_load_all(render_menu_yaml(p)):
            if isinstance(d, dict) and d.get('kind') == 'Pipeline':
                pipes[d['metadata']['name']] = d['spec']
    assert pipes, '카탈로그 Pipeline 을 하나도 못 읽음'
    checked = 0
    for p in sorted(glob.glob('03.add-app-in-organization/**/*.yaml', recursive=True)):
        runs = []
        for d in yaml.safe_load_all(render_menu_yaml(p)):
            if not isinstance(d, dict):
                continue
            if d.get('kind') == 'PipelineRun':
                runs.append(d['spec'])
            elif d.get('kind') == 'TriggerTemplate':
                runs += [rt['spec'] for rt in d['spec'].get('resourcetemplates', [])
                         if rt.get('kind') == 'PipelineRun']
        for run in runs:
            ref = task_ref_name(run.get('pipelineRef') or {})
            if ref is None:
                continue
            assert ref in pipes, f'{p}: pipelineRef {ref!r} 인 Pipeline 없음'
            sp = pipes[ref]
            passed = {x['name'] for x in run.get('params', [])}
            decl   = {x['name'] for x in sp.get('params', [])}
            need   = {x['name'] for x in sp.get('params', []) if 'default' not in x}
            ws     = {x['name'] for x in sp.get('workspaces', []) if not x.get('optional')}
            got    = {x['name'] for x in run.get('workspaces', [])}
            assert passed - decl <= exempt, \
                f'{p} -> {ref}: 파이프라인이 선언 안 한 param {sorted(passed - decl - exempt)}'
            assert need <= passed, f'{p} -> {ref}: 필수 param 누락 {sorted(need - passed)}'
            assert ws <= got,     f'{p} -> {ref}: 필수 workspace 누락 {sorted(ws - got)}'
            checked += 1
    assert checked >= 30, f'실제로 검증한 PipelineRun {checked}개 (30개 이상 기대)'


# ── 프론트 컨테이너 권한/포트 ───────────────────────────
@check('프론트: 비특권 포트 + escalation 금지 + nginx listen 일치')
def _():
    # 8080 으로 내려서 NET_BIND_SERVICE / privilege escalation 이 필요없다.
    # escalation 을 켜면 polaris 가 danger 로 잡아 빌드를 막는다.
    for top in templates():
        if not top.startswith('sample-frontend-'):
            continue
        docs = render(f'{top}/base/manifest.yaml', base_data())
        c = [d for d in docs if d['kind'] == 'Deployment'][0]['spec']['template']['spec']['containers'][0]
        sc = c['securityContext']
        assert sc['allowPrivilegeEscalation'] is False, \
            f'{top}: allowPrivilegeEscalation={sc["allowPrivilegeEscalation"]}'
        assert not sc['capabilities'].get('add'), \
            f'{top}: capabilities.add={sc["capabilities"].get("add")} (비특권 포트엔 불필요)'
        port = c['ports'][0]['containerPort']
        assert port >= 1024, f'{top}: containerPort={port} 는 특권 포트라 capability 가 필요해진다'
        # Service 는 이름참조로 컨테이너를 따라간다
        for s_ in (d for d in docs if d['kind'] == 'Service'):
            tp = s_['spec']['ports'][0]['targetPort']
            assert tp in (port, c['ports'][0]['name']), \
                f'{top}/{s_["metadata"]["name"]}: targetPort {tp!r} 가 컨테이너 {port} 와 안 맞음'
        # nginx 가 그 포트를 실제로 듣는지
        for env in ENVS:
            cm = render(f'{top}/overlays/{env}/configmap.yaml', base_data())[0]
            conf = cm['data']['default.conf']
            assert f'listen {port};' in conf, \
                f'{top}/{env}: default.conf 가 listen {port} 가 아님'


if __name__ == '__main__':
    print(f'\n{len(_failed)} 실패' if _failed else '\n\033[92m전체 통과\033[0m')
    sys.exit(1 if _failed else 0)
