#!/usr/bin/env python3
"""Check every file here against the short list of access this platform needs. No cloud calls.

  python3 scripts/check.py [--before FOLDER]    FOLDER holds main's copy
  python3 scripts/check.py --self-test          prove that known mistakes are refused
  python3 scripts/check.py --publish-condition  print the publish rule's condition on one line
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# A copy of this project changes these values, and the same values in the files.
PREFIX = "pf-b62b8328"
NUMBER = "343778558946"  # the management project's number
OWNER = "platform-factory"
OWNER_ID = "310706898"  # OWNER's number on GitHub
# The repositories that may publish images, with their numbers on GitHub, and the workflow each one uses.
PUBLISHING = {
    "publish-hello-world.yml": {"hello-world": "1495124721"},
    "publish-service.yml": {"loki": "1519148160", "mimir": "1519148286", "grafana": "1519148423",
                            "pulp": "1519916100"},
}
# Every environment, and the domains that have a project in it. The folder's name is also the name of
# apps/files/<folder>.json in platform-management.
ENVIRONMENTS = {"dev": ["orders"], "staging": ["orders"], "prod": ["orders"],
                "sharednp": ["cicd", "observe"], "sharedprd": ["cicd", "observe"]}
# The number of each environment's platform project. The image scanner in that cluster, and nothing else
# there, may download the service images to look for known flaws.
SCANNING = {"dev": "417042714477", "staging": "115289428856", "prod": "736503914313",
            "sharednp": "379276399214", "sharedprd": "641990866608"}
SCANNER = "ns/platform-trivy/sa/trivy-operator"  # its namespace and account in Kubernetes
# The same for the signature checker, which reads the signed build record that is stored with each image.
# Only the environments listed here have one.
VERIFYING = {"dev": "417042714477"}
VERIFIER = "ns/platform-signatures/sa/policy-controller-webhook"

MANAGEMENT = PREFIX + "-mgmt"
REGISTRY = f"projects/{MANAGEMENT}/locations/us-central1/repositories/workloads"
PUBLISHER = f"pf-image-publisher@{MANAGEMENT}.iam.gserviceaccount.com"
POOL = "locations/global/workloadIdentityPools/pf-images"
IAM = "iam.cnrm.cloud.google.com/v1beta1"


def folders():
    return [*ENVIRONMENTS, "images"]


def belongs():
    """Every file that may be here. Argo CD applies whatever is in the folders, and people run scripts/
    with their own login, so a file with a surprising name could do harm unread."""
    return {
        ".github/workflows/check.yml", ".gitignore", "CITATION.cff", "LICENSE", "NOTICE", "README.md",
        "scripts/check.py", "scripts/compare.py", "images/pull.yaml", "images/publish.yaml",
        *(f"{env}/nodes.yaml" for env in ENVIRONMENTS),
    }


def allowed():
    """Every grant that may exist: folder, name, target, role, who. Nothing else passes.

    Config Connector cannot edit a grant, so a grant that changes here needs a new name too.
    platform-management looks for the machine grants by name when it installs a cluster.
    """
    registry = ("artifactregistry", "ArtifactRegistryRepository", REGISTRY)
    for env in ENVIRONMENTS:
        project = ("resourcemanager", "Project", f"projects/{PREFIX}-{env}-platform")
        nodes = f"serviceAccount:gke-{env}-nodes@{PREFIX}-{env}-platform.iam.gserviceaccount.com"
        yield env, f"{env}-node-runtime", project, "roles/container.defaultNodeServiceAccount", nodes
        yield env, f"{env}-node-pull", project, "roles/artifactregistry.reader", nodes
        yield "images", f"{env}-image-pull", registry, "roles/artifactregistry.reader", nodes
    for env, number in SCANNING.items():
        pool = f"projects/{number}/locations/global/workloadIdentityPools/{PREFIX}-{env}-platform.svc.id.goog"
        yield "images", f"{env}-image-scan", registry, "roles/artifactregistry.reader", f"principal://iam.googleapis.com/{pool}/subject/{SCANNER}"
    for env, number in VERIFYING.items():
        pool = f"projects/{number}/locations/global/workloadIdentityPools/{PREFIX}-{env}-platform.svc.id.goog"
        yield "images", f"{env}-image-verify", registry, "roles/artifactregistry.reader", f"principal://iam.googleapis.com/{pool}/subject/{VERIFIER}"
    yield "images", "publisher-image-push", registry, "roles/artifactregistry.writer", "serviceAccount:" + PUBLISHER
    account = ("iam", "IAMServiceAccount", f"projects/{MANAGEMENT}/serviceAccounts/{PUBLISHER}")
    for repositories in PUBLISHING.values():
        for name, number in repositories.items():
            runs = f"principalSet://iam.googleapis.com/projects/{NUMBER}/{POOL}/attribute.repository_id/{number}"
            yield "images", f"{name}-publisher", account, "roles/iam.workloadIdentityUser", runs


def metadata(name):
    return {
        "name": name,
        "namespace": "platform-access",
        # Deleting the object must never remove the access itself.
        "annotations": {"cnrm.cloud.google.com/deletion-policy": "abandon"},
    }


def grant(name, target, role, member):
    group, kind, external = target
    ref = {"apiVersion": f"{group}.cnrm.cloud.google.com/v1beta1", "kind": kind, "external": external}
    return {
        "apiVersion": IAM,
        "kind": "IAMPolicyMember",
        "metadata": metadata(name),
        "spec": {"resourceRef": ref, "role": role, "member": member},
    }


def in_use(text=""):
    """What a publish rule names: {workflow: (commit, repository numbers)}. Without a rule, everything in PUBLISHING.

    So a workflow or a repository can be allowed in PUBLISHING first and used later. This only picks from
    PUBLISHING. The rule itself is then written anew and compared letter by letter.
    """
    rules = {}
    for part in text.split(" || "):
        for workflow, repositories in PUBLISHING.items():
            if commit := re.search(f"/{re.escape(workflow)}@([0-9a-f]{{40}})'", part):
                named = [number for number in repositories.values() if f"'{number}'" in part]
                rules[workflow] = commit[1], named or [*repositories.values()]
    return rules or {workflow: ("ONE FULL COMMIT", [*each.values()]) for workflow, each in PUBLISHING.items()}


def condition(rules):
    """What Google asks of a GitHub run: one whole rule for each publish workflow, with "or" between them."""
    parts = []
    for workflow in PUBLISHING:
        if workflow in rules:
            commit, repositories = rules[workflow]
            numbers = [f"'{number}'" for number in repositories]
            which = f"=={numbers[0]}" if len(numbers) == 1 else f" in [{', '.join(numbers)}]"
            # An owner of a repository can add a machine of their own to it. Google must not believe that one.
            # Hello World's rule is older and gets this when it moves to the shared workflow.
            hosted = "" if workflow == "publish-hello-world.yml" else " && assertion.runner_environment=='github-hosted'"
            parts.append(
                f"assertion.repository_owner_id=='{OWNER_ID}' && assertion.repository_id{which}"
                f" && assertion.ref=='refs/heads/main' && assertion.event_name=='push'{hosted}"
                f" && assertion.job_workflow_ref=='{OWNER}/platform-workflows/.github/workflows/{workflow}@{commit}'"
            )
    return " || ".join(parts)


def trust(rules):
    """The publish rule. Only the commits, and which of the allowed repositories it names, may change."""
    return {
        "apiVersion": IAM,
        "kind": "IAMWorkloadIdentityPoolProvider",
        "metadata": metadata("publish"),
        "spec": {
            "resourceID": "publish",
            "location": "global",
            "projectRef": {"external": f"projects/{MANAGEMENT}"},
            "workloadIdentityPoolRef": {"external": f"projects/{MANAGEMENT}/{POOL}"},
            "oidc": {"issuerUri": "https://token.actions.githubusercontent.com"},
            "attributeMapping": {
                "google.subject": "assertion.sub",
                "attribute.repository_id": "assertion.repository_id",
                "attribute.repository_owner_id": "assertion.repository_owner_id",
            },
            "attributeCondition": condition(rules),
        },
    }


def misplaced(root):
    """Return every path that does not belong here."""
    wrong, known = [], belongs()
    for place, inner, files in os.walk(root):
        here = Path(place)
        if here == root:
            # Git never commits this name. In a worktree it is a file.
            inner[:], files = ([name for name in names if name != ".git"] for names in (inner, files))
        elif not inner and not files:
            # Git shows a submodule this way. Argo CD would fetch what it points to.
            wrong.append(f"{here.relative_to(root)}: an empty folder")
        for name in (*inner, *files):
            path = here / name
            if path.is_symlink() or (name in files and path.relative_to(root).as_posix() not in known):
                wrong.append(f"{path.relative_to(root)}: does not belong here. belongs() in scripts/check.py lists what does")
    return sorted(wrong)


# Python and Argo CD read the clever parts of YAML differently, so a file could show one grant to this
# check and another to Argo CD. Only plain "name: value" lines and the line between objects are left.
PLAIN = (
    yaml.StreamStartToken, yaml.StreamEndToken, yaml.DocumentStartToken, yaml.BlockMappingStartToken,
    yaml.BlockEndToken, yaml.KeyToken, yaml.ValueToken, yaml.ScalarToken,
)


class Strict(yaml.SafeLoader):
    """Refuse a file that writes the same line twice. YAML would silently keep the last one."""

    def construct_mapping(self, node, deep=False):
        keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        if len(set(keys)) != len(node.value):
            raise yaml.YAMLError("the same key appears twice")
        return super().construct_mapping(node, deep)


def read(path):
    """Return the objects in one file."""
    text = path.read_bytes().decode("ascii")
    if re.search(r"[^\n -~]|\\", text) or re.search(r"^---.", text, re.M) or "+argocd:" in text:
        raise ValueError("a hidden character, a backslash, text after ---, or a note that Argo CD obeys")
    for token in yaml.scan(text):
        if not isinstance(token, PLAIN) or getattr(token, "value", "") == "<<":
            raise ValueError(f"line {token.start_mark.line + 1}: only plain 'name: value' lines belong here")
    return list(yaml.load_all(text, Strict))


def load(root):
    """Return (folder, object) for every object. A folder that is not there yet has none."""
    found = []
    for folder in folders():
        for path in sorted((root / folder).glob("*")):
            try:
                found += [(folder, doc) for doc in read(path)]
            except (ValueError, yaml.YAMLError) as error:
                raise ValueError(f"{folder}/{path.name}: {error}") from None
    return found


def difference(have, want, place=""):
    """Return the first line that differs."""
    if isinstance(have, dict) and isinstance(want, dict):
        for key in (*want, *have):
            if have.get(key) != want.get(key):
                return difference(have.get(key), want.get(key), f"{place}.{key}")
    return f"{place[1:] or 'the object'} should be {want!r}"


def contents(root, places):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for folder in places for path in (root / folder).rglob("*") if path.is_file()}


def problems(root, before=None):
    if wrong := misplaced(root):
        return wrong
    try:
        found = load(root)
    except ValueError as error:
        return [str(error)]
    expected, seen = {(folder, name): grant(name, *rest) for folder, name, *rest in allowed()}, set()
    for folder, doc in found:
        try:
            name = str(doc["metadata"]["name"])
            if name == "publish":
                expected["images", name] = trust(in_use(str(doc["spec"].get("attributeCondition"))))
        except (AttributeError, KeyError, TypeError):
            wrong.append(f"{folder}: an object is not complete")
            continue
        if (folder, name) not in expected:
            wrong.append(f"{folder}: {name} is not on the allowed list in scripts/check.py")
        elif doc != expected[folder, name]:
            wrong.append(f"{folder}: {name}: {difference(doc, expected[folder, name])}")
        elif (folder, name) in seen:
            wrong.append(f"{folder}: {name} is here twice")
        seen.add((folder, name))
    if ("images", "publish") not in seen:
        wrong.append("images: the publish rule is missing")
    # The first pull request has nothing to compare with.
    if before and (before / "images").is_dir():
        if all(contents(root, places) != contents(before, places) for places in (folders(), ("scripts", ".github"))):
            wrong.append("scripts/ or .github/ and the access files changed together. Use two pull requests, "
                         "so the change to what runs is read by itself")
    return wrong


def sample(root, commit="0" * 40):
    """Write a whole made-up copy, so these tests do not depend on today's files."""
    objects = {}
    for folder, name, *rest in allowed():
        path = "images/pull.yaml" if folder == "images" else f"{folder}/nodes.yaml"
        objects.setdefault(path, []).append(grant(name, *rest))
    objects["images/publish.yaml"] = [trust({workflow: (commit, numbers) for workflow, (_, numbers) in in_use().items()})]
    for name in belongs():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("---\n".join(yaml.safe_dump(doc, sort_keys=False, width=999) for doc in objects.get(name, [])))


DEV, PULL, RULE = "dev/nodes.yaml", "images/pull.yaml", "images/publish.yaml"
# Each case edits one file and must be refused.
MISTAKES = {
    "owner on a project": (DEV, "container.defaultNodeServiceAccount", "owner"),
    "a role that can grant access": (PULL, "artifactregistry.reader", "artifactregistry.admin"),
    "another environment's project": (DEV, f"projects/{PREFIX}-dev", f"projects/{PREFIX}-prod"),
    "another environment's machines": (DEV, f"gke-dev-nodes@{PREFIX}-dev", f"gke-prod-nodes@{PREFIX}-prod"),
    "a person": (PULL, "member: serviceAccount:pf-image-publisher", "member: user:pf-image-publisher"),
    "everybody": (PULL, f"member: serviceAccount:{PUBLISHER}", "member: allUsers"),
    "a management account": (PULL, "/serviceAccounts/pf-image-publisher@", "/serviceAccounts/pf-deployer@"),
    "the management project": (DEV, f"projects/{PREFIX}-dev-platform", f"projects/{MANAGEMENT}"),
    "a scanner that can upload": (PULL, "  role: roles/artifactregistry.reader\n  member: principal:", "  role: roles/artifactregistry.writer\n  member: principal:"),
    "another program in the scanner's cluster": (PULL, "/sa/trivy-operator", "/sa/default"),
    "the same name in another namespace": (PULL, "/ns/platform-trivy/", "/ns/orders/"),
    "everything in the scanner's cluster": (PULL, "/subject/" + SCANNER, "/*"),
    "another cluster's scanner": (PULL, f"{PREFIX}-dev-platform.svc", f"{PREFIX}-prod-platform.svc"),
    "another program in the signature checker's cluster": (PULL, "/sa/policy-controller-webhook", "/sa/default"),
    "the signature checker's name in another namespace": (PULL, "/ns/platform-signatures/", "/ns/orders/"),
    "everything in the signature checker's cluster": (PULL, "/subject/" + VERIFIER, "/*"),
    "a signature checker in a cluster that has none": (PULL, "name: dev-image-verify", "name: staging-image-verify"),
    "another project's number": (PULL, "projects/201/", "projects/202/"),
    "every repository": (PULL, "attribute.repository_id/101", "*"),
    "a repository that may not publish": (PULL, "attribute.repository_id/101", "attribute.repository_id/999"),
    "the other pool": (RULE, "pf-images", "pf-github"),
    "no abandon mark": (DEV, "deletion-policy: abandon", "deletion-policy: delete"),
    "another namespace": (DEV, "namespace: platform-access", "namespace: environments"),
    "an object by name": (DEV, "external: projects/", "name: "),
    "an extra line": (DEV, "  role: roles/container", "  condition:\n    title: x\n  role: roles/container"),
    "a line twice": (DEV, "  role: roles/container", "  role: roles/owner\n  role: roles/container"),
    "a whole-policy object": (DEV, "kind: IAMPolicyMember", "kind: IAMPolicy"),
    "a name that is not on the list": (DEV, "name: dev-node-pull", "name: dev-node-reader"),
    "two grants with one name": (DEV, "name: dev-node-runtime", "name: dev-node-pull"),
    "any branch": (RULE, " && assertion.ref=='refs/heads/main'", ""),
    "pull requests": (RULE, "event_name=='push'", "event_name=='pull_request'"),
    "or instead of and": (RULE, "&& assertion.job_workflow_ref", "|| assertion.job_workflow_ref"),
    "a branch, not a commit": (RULE, "@" + "0" * 40, "@main"),
    "a short commit": (RULE, "@" + "0" * 40, "@" + "0" * 7),
    "another repository": (RULE, "repository_id=='101'", "repository_id=='999'"),
    "one more repository": (RULE, "in ['102', '103']", "in ['102', '103', '999']"),
    "the same repository twice": (RULE, "in ['102', '103']", "in ['102', '102']"),
    "no repository": (RULE, "in ['102', '103']", "in []"),
    "any repository but one": (RULE, "in ['102', '103']", "!='102'"),
    "somebody's own machine": (RULE, "'github-hosted'", "'self-hosted'"),
    "any machine": (RULE, " && assertion.runner_environment=='github-hosted'", ""),
    "a repository with the other workflow": (RULE, "in ['102', '103']", "in ['101', '103']"),
    "another workflow": (RULE, "publish-many.yml", "publish-other.yml"),
    "another owner's workflow": (RULE, f"'{OWNER}/platform-workflows", "'someone-else/platform-workflows"),
    "one more rule": (RULE, " || ", " || true || "),
    "a rule for everyone at the end": (RULE, "@" + "0" * 40 + "'\n", "@" + "0" * 40 + "' || true\n"),
    "another rule": (RULE, "name: publish", "name: publish-too"),
    "no publish rule": (RULE, "kind: IAMWorkloadIdentityPoolProvider", "kind: IAMWorkloadIdentityPool"),
    "a mapping line missing": (RULE, "    attribute.repository_owner_id: assertion.repository_owner_id\n", ""),
    "another issuer": (RULE, "token.actions.githubusercontent.com", "example.com"),
    "a wrong provider name": (RULE, "resourceID: publish", "resourceID: publlish"),
    "not YAML": (DEV, "spec:", "spec: ["),
    "an empty object": (DEV, "---", "---\n---"),
    # Python and Argo CD read each of these differently, or Argo CD skips the file.
    "lines merged in": (DEV, "spec:\n", "spec:\n  <<:\n    role: roles/owner\n"),
    "lines merged in by tag": (DEV, "spec:\n", "spec:\n  !!merge x:\n    role: roles/owner\n"),
    "a value in braces": (DEV, "spec:\n", "spec:\n  <<: {role: roles/owner}\n"),
    "a mark in braces": (DEV, "annotations:\n    cnrm.cloud.google.com/deletion-policy: abandon", "annotations: {cnrm.cloud.google.com/deletion-policy: abandon}"),
    "a value by reference": (DEV, "role: roles/container", "role: &x roles/container"),
    "a tag": (DEV, "role: roles/container", "role: !!str roles/container"),
    "a backslash, which Argo CD may refuse": (DEV, "role: roles/container.defaultNodeServiceAccount", 'role: "roles\\/container.defaultNodeServiceAccount"'),
    "an early end": (DEV, "---", "...\n---"),
    "text after the line between objects": (DEV, "---", "--- # x"),
    "a note that Argo CD obeys": (DEV, "spec:", "# +argocd:skip-file-rendering\nspec:"),
    "a hidden character": (DEV, "apiVersion", "\ufeffapiVersion"),
    "a hidden line": (DEV, "spec:", "# x\rkind: List\nspec:"),
    "an old Mac line end, which hides the second object": (DEV, "\n---\n", "\r---\n"),
}


def self_test():
    failed = []
    # The commands themselves must fail too, and never print a condition from a wrong file. They know
    # this copy's own environments, so this comes first.
    with tempfile.TemporaryDirectory() as temporary:
        sample(Path(temporary))
        rule = Path(temporary) / RULE
        rule.write_text(rule.read_text().replace("event_name=='push'", "event_name=='x'"))
        for option in ([], ["--publish-condition"]):
            done = subprocess.run([sys.executable, __file__, "--root", temporary, *option], capture_output=True, text=True)
            assert done.returncode == 1 and "attributeCondition should be" in done.stdout + done.stderr, done
            assert not (option and done.stdout), done
    # Made-up environments, like the made-up files, so a copy with others can run this too.
    ENVIRONMENTS.clear()
    ENVIRONMENTS.update(dev=["orders"], staging=["orders"], prod=["orders"])
    SCANNING.clear()
    SCANNING.update(dev="201", staging="202", prod="203")
    VERIFYING.clear()
    VERIFYING.update(dev="201")
    PUBLISHING.clear()
    PUBLISHING.update({"publish-one.yml": {"first": "101"}, "publish-many.yml": {"second": "102", "third": "103"}})

    def refused(title, change, before=None):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary)
            sample(copy)
            change(copy)
            if not problems(copy, before):
                failed.append(title)

    def edit(name, old, new):
        def change(copy):
            text = (copy / name).read_text()
            assert old in text, f"{name} has no {old!r}"
            (copy / name).write_bytes(text.replace(old, new).encode())
        return change

    def add(name):
        def change(copy):
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            (copy / name).write_text("")
        return change

    def link(copy):
        (copy / DEV).rename(copy / "NOTICE")
        (copy / DEV).symlink_to("../NOTICE")

    def swap(copy):
        (copy / "dev").rename(copy / "x")
        (copy / "staging").rename(copy / "dev")
        (copy / "x").rename(copy / "staging")

    for title, case in MISTAKES.items():
        refused(title, edit(*case))
    for name in ("dev/extra.yaml", "dev/extra.json", "dev/.argocd-source.yaml", "images/more/extra.yaml",
                 "Scripts/argparse.py", "scripts/yaml/__init__.py", "scripts/__pycache__/check.cpython-313.pyc",
                 "pip.py", ".gitmodules", ".gitattributes", ".github/workflows/other.yml"):
        refused(name, add(name))
    refused("two folders swapped", swap)
    refused("a YAML directive", lambda copy: (copy / DEV).write_text("%YAML 1.1\n---\n" + (copy / DEV).read_text()))
    refused("one object twice", lambda copy: (copy / DEV).write_text("---\n".join([(copy / DEV).read_text()] * 2)))
    refused("a submodule", lambda copy: (copy / DEV).unlink())
    refused("a linked file", link)
    refused("no rule at all", lambda copy: (copy / RULE).write_text(""))
    with tempfile.TemporaryDirectory() as temporary:
        now, new = Path(temporary) / "now", Path(temporary) / "new"
        sample(now)
        sample(new)
        assert not problems(new, now), problems(new, now)
        for name in ("scripts/compare.py", ".github/workflows/check.yml"):
            refused(f"{name} and a rule in one pull request", lambda copy: (
                sample(copy, "1" * 40), (copy / name).write_text("# changed\n")), now)
        # The ordinary changes must pass: a new publish commit, one workflow of two, a repository that is allowed but
        # not used yet or no longer, a script alone, the first pull request.
        sample(new, "1" * 40)
        assert not problems(new, now), problems(new, now)
        one, many = "publish-one.yml", "publish-many.yml"
        for rules in ({one: ("1" * 40, ["101"])}, {many: ("1" * 40, ["102", "103"])}, {many: ("1" * 40, ["103"])},
                      {one: ("0" * 40, ["101"]), many: ("0" * 40, ["102"])}):
            (new / RULE).write_text(yaml.safe_dump(trust(rules), sort_keys=False, width=999))
            assert not problems(new, now), problems(new, now)
        sample(new)
        (new / "scripts/compare.py").write_text("# changed\n")
        assert not problems(new, now), problems(new, now)
        assert not problems(new, Path(temporary) / "empty")
    print("Known mistakes that were NOT refused:", failed or "none")
    return bool(failed)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--root", type=Path, default=ROOT)
    cli.add_argument("--before", type=Path)
    cli.add_argument("--self-test", action="store_true")
    cli.add_argument("--publish-condition", action="store_true")
    args = cli.parse_args()
    if args.self_test:
        sys.exit(self_test())
    found = problems(args.root, args.before)
    if args.publish_condition:
        if found:
            sys.exit("\n".join(found))  # to stderr, so a problem can never be taken for a condition
        print(next(doc for _, doc in load(args.root) if doc["metadata"]["name"] == "publish")["spec"]["attributeCondition"])
    else:
        print("\n".join(found) or "Every file grants only access on the allowed list.")
    sys.exit(bool(found))
