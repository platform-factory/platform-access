#!/usr/bin/env python3
"""Compare this repository with the access that really exists in Google Cloud. Reads only.

  python3 scripts/compare.py [--known FILE]   run by a person, with their own gcloud login
  python3 scripts/compare.py --self-test      no cloud calls

It reads all access from the organization down to every environment project, not only what is in
these files. FILE is a private list of the access that is written down somewhere else, one per
line, exactly as this script prints it. A line that starts with # is a note. Keep FILE and this
script's output out of public places: they name people and list live access.

Exit 0: the same. Exit 1: something differs. Exit 2: could not read everything, or crashed, so no answer.
"""
import argparse
import io
import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.dont_write_bytecode = True  # check.py allows nothing else in this folder, saved bytecode included
try:
    import check
    from check import ENVIRONMENTS, MANAGEMENT, NUMBER, POOL, PREFIX, PUBLISHER, REGISTRY, ROOT
except Exception as error:  # most likely PyYAML is not installed. Python would exit 1, "something differs"
    print(f"STOP, no answer: could not load check.py ({error!r})", file=sys.stderr)
    raise SystemExit(2)

# Google runs these accounts itself and gives each one role, in its own project. N is the project's
# number. Another role, or another project's number, is reported like any other access.
AGENTS = {
    "N@cloudservices": "roles/compute.instanceGroupManagerServiceAgent",
    "service-N@cloud-filer.iam": "roles/file.serviceAgent",
    "service-N@compute-system.iam": "roles/compute.serviceAgent",
    "service-N@container-engine-robot.iam": "roles/container.serviceAgent",
    "service-N@containerregistry.iam": "roles/containerregistry.ServiceAgent",
    "service-N@gcp-sa-artifactregistry.iam": "roles/artifactregistry.serviceAgent",
    "service-N@gcp-sa-gkenode.iam": "roles/container.defaultNodeServiceAgent",
    "service-N@gcp-sa-ns-authz.iam": "roles/networksecurity.authzServiceAgent",
    "service-N@gcp-sa-pubsub.iam": "roles/pubsub.serviceAgent",
    "service-N@service-networking.iam": "roles/servicenetworking.serviceAgent",
}
POOLS, IMAGES = f"projects/{MANAGEMENT}/{POOL}".rsplit("/", 1)
# Who changed the registry, the publisher account, GitHub's logins to Google Cloud, or access to the
# whole management project. An account's changes carry its number, not its name, so they are found by label.
CHANGES = (
    'logName:"cloudaudit.googleapis.com%2Factivity" AND ('
    f'protoPayload.resourceName:"{REGISTRY}" OR '
    f'protoPayload.resourceName:"{POOL.rsplit("/", 1)[0]}" OR '
    '(resource.type="project" AND protoPayload.methodName:"SetIamPolicy") OR '
    f'(resource.type="service_account" AND resource.labels.email_id="{PUBLISHER}"))'
)


def stop(why):
    print("STOP, no answer: " + why, file=sys.stderr)
    raise SystemExit(2)


def gcloud(*args):
    command = f"gcloud {' '.join(args[:4])}"
    try:
        done = subprocess.run(["gcloud", *args, "--format=json"], capture_output=True, text=True,
                              timeout=120, stdin=subprocess.DEVNULL)
        answer = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        stop(f"no readable answer from {command}")
    if done.returncode or answer is None:
        stop(f"could not read: {command}")
    return answer


def grants(place, policy):
    return {
        (place, row["role"], who, (row.get("condition") or {}).get("expression", ""))
        for row in policy.get("bindings", []) for who in row["members"]
    }


def line(grant):
    place, role, who, condition = grant
    return f"{place}  {role}  {who}" + (f"  if {condition}" if condition else "")


def sort_out(live, wanted, numbers, known, logins=frozenset()):
    """Return what is missing, unexpected, gone from the private list, and how many are Google's own."""
    google = {(place, role, f"serviceAccount:{name.replace('N', number, 1)}.gserviceaccount.com", "")
              for place, number in numbers.items() for name, role in AGENTS.items()}
    extra = {line(grant) for grant in live - wanted - google} | logins
    missing = sorted(line(grant) for grant in wanted - live)
    return missing, sorted(extra - known), sorted(known - extra), len(live & google)


def wanted_here(root):
    """What the files ask for: grants, and the publish rule in Google's own words."""
    wanted, rule = set(), {}
    for _, doc in check.load(root):
        spec = doc["spec"]
        if doc["kind"] == "IAMPolicyMember":
            wanted.add((spec["resourceRef"]["external"], spec["role"], spec["member"], ""))
        else:
            rule = {key: spec[key] for key in ("attributeCondition", "attributeMapping", "oidc")}
    return wanted, rule


def projects_here():
    """Every project that check.py expects in the environments folder."""
    return [f"{PREFIX}-{env}-{part}" for env, domains in ENVIRONMENTS.items() for part in ("platform", *domains)]


def read_projects():
    """Return every project directly in the environments folder, and its number."""
    expected = projects_here()
    # All of them share one folder, so ask for the first.
    folder = gcloud("projects", "describe", expected[0])["parent"]
    if folder["type"] != "folder":
        stop("the environment projects are not in a folder")
    found = gcloud("projects", "list", f"--filter=parent.id={folder['id']} parent.type=folder")
    projects = {project["projectId"]: project["projectNumber"] for project in found}
    if missing := sorted(set(expected) - projects.keys()):
        stop("not found in the environments folder: " + ", ".join(missing))
    return projects


def read_live(projects):
    """Return every grant, every wrong setting, the logins that are not in these files, the publish
    rule's providers, and who changed them."""
    management = "--project=" + MANAGEMENT
    live, wrong, logins = set(), [], set()
    for name in projects:
        # One call gives the project's own access and what it inherits from the folder and organization.
        for level in gcloud("projects", "get-ancestors-iam-policy", name):
            live |= grants(f"{level['type']}s/{level['id']}", level["policy"])
        for account in gcloud("iam", "service-accounts", "list", "--project=" + name):
            email = account["email"]
            live |= grants(f"projects/{name}/serviceAccounts/{email}",
                           gcloud("iam", "service-accounts", "get-iam-policy", email, "--project=" + name))
            if gcloud("iam", "service-accounts", "keys", "list", "--iam-account=" + email,
                      "--managed-by=user", "--project=" + name):
                wrong.append(f"{email} has a downloaded key")
            if email == PUBLISHER and account.get("disabled"):
                wrong.append("the publisher account is off")
    registry = (REGISTRY.rsplit("/", 1)[1], "--location=us-central1", management)
    live |= grants(REGISTRY, gcloud("artifacts", "repositories", "get-iam-policy", *registry))
    settings = gcloud("artifacts", "repositories", "describe", *registry)
    if not settings.get("dockerConfig", {}).get("immutableTags"):
        wrong.append("the registry lets an image tag be moved to another image")
    command, where, providers = ("iam", "workload-identity-pools"), ("--location=global", management), []
    pools = {pool["name"].rsplit("/", 1)[1]: pool for pool in gcloud(*command, "list", *where)}
    pools.pop(MANAGEMENT + ".svc.id.goog", None)  # Google makes and runs this one for the cluster
    if pools.get(IMAGES, {}).get("state") != "ACTIVE" or pools[IMAGES].get("disabled"):
        wrong.append(f"the {IMAGES} pool is off or missing")
    for name in pools:
        live |= grants(f"{POOLS}/{name}", gcloud(*command, "get-iam-policy", name, *where))
        found = gcloud(*command, "providers", "list", "--workload-identity-pool=" + name, *where)
        if name == IMAGES:
            providers = found
        else:
            logins |= {f"{POOLS}/{name}  login  {json.dumps(part, sort_keys=True)}" for part in (pools[name], *found)}
    return live, wrong, logins, providers, gcloud("logging", "read", CHANGES, "--freshness=30d", management)


def rule_differences(providers, rule):
    # Every provider in a pool can speak for the same repository, so there must be only one.
    if len(providers) != 1:
        return [f"the pool has {len(providers)} providers, expected 1"]
    live = dict(providers[0])
    wrong = [] if live.pop("name").endswith("/providers/publish") else ["the provider has another name"]
    wrong += [] if live.pop("state") == "ACTIVE" else ["the provider is not active"]
    # Anything left must match. That includes settings the files do not have, such as "disabled".
    return wrong + [f"publish rule: {key} differs" for key in sorted(live.keys() | rule.keys())
                    if live.get(key) != rule.get(key)]


def change(entry):
    what = entry["protoPayload"]
    refused = "  (refused)" if what.get("status", {}).get("code") else ""
    return (f"{entry['timestamp'][:16]}  {what['methodName'].rsplit('.', 1)[-1]}  "
            f"{what.get('authenticationInfo', {}).get('principalEmail', 'unknown')}  "
            f"{what['resourceName'].rsplit('/', 1)[-1]}{refused}")


def compare(known):
    """Print every difference and return how many kinds there are."""
    wanted, rule = wanted_here(ROOT)
    projects = {MANAGEMENT: NUMBER, **read_projects()}
    live, wrong, logins, providers, changes = read_live(projects)
    numbers = {"projects/" + name: number for name, number in projects.items()}
    missing, extra, gone, agents = sort_out(live, wanted, numbers, known, logins)
    wrong += rule_differences(providers, rule)
    # A change to these that was made and put back leaves no difference. It does leave a line here.
    changes = list(dict.fromkeys(map(change, changes)))
    for title, rows in (("MISSING in Google Cloud", missing),
                        ("EXTRA, not in Git or on the private list", extra),
                        ("On the private list but gone, so remove the line", gone),
                        ("SETTINGS that differ", wrong)):
        print(f"{title}: {len(rows)}", *rows, sep="\n  ")
    print(f"Same in both: {len(live & wanted)}. On the private list: {len(known) - len(gone)}. "
          f"Google's own: {agents}.")
    print("Changes to image publishing, GitHub's logins or access to the management project in the last "
          "30 days, for you to recognize: "
          f"{len(changes)}", *changes, sep="\n  ")
    print("Projects read:", *sorted(projects))
    print("Not compared: access set on one single thing, such as a subnet, a bucket or another "
          "registry, the billing account, what a custom role allows, projects in a subfolder, deny "
          "rules, the cluster's own identity pool, and access Google's own accounts have lost.")
    return sum(map(bool, (missing, extra, gone, wrong)))


def self_test():
    wanted, rule = wanted_here(ROOT)
    project = f"projects/{PREFIX}-dev-platform"
    numbers = {project: "1", f"projects/{PREFIX}-dev-orders": "2"}
    maker = f"serviceAccount:pf-platform-access@{MANAGEMENT}.iam.gserviceaccount.com"
    google = "serviceAccount:service-{}@{}.iam.gserviceaccount.com"
    quiet = {(project, "roles/compute.serviceAgent", google.format(1, "compute-system"), "")}
    assert sort_out(wanted | quiet, wanted, numbers, set()) == ([], [], [], 1)
    # Losing a limit must show, even when the limited grant is on the private list.
    limited = ("folders/1", "roles/resourcemanager.projectIamAdmin", maker, "only two roles")
    open_ended = (*limited[:3], "")
    assert sort_out(wanted | {limited}, wanted, numbers, {line(limited)}) == ([], [], [], 0)
    assert sort_out(wanted | {limited, open_ended}, wanted, numbers, {line(limited)})[1] == [line(open_ended)]
    assert sort_out(wanted | {open_ended}, wanted, numbers, {line(limited)})[1:3] == (
        [line(open_ended)], [line(limited)])
    for bad in (
        (project, "roles/owner", maker, ""),
        (REGISTRY, "roles/owner", maker, ""),
        ("organizations/1", "roles/owner", "user:someone@example.com", ""),
        (project, "roles/viewer", "serviceAccount:1-compute@developer.gserviceaccount.com", ""),
        (project, "roles/editor", "serviceAccount:1@cloudservices.gserviceaccount.com", ""),
        (project, "roles/compute.serviceAgent", google.format(2, "compute-system"), ""),
        (project, "roles/container.serviceAgent", google.format(1, "compute-system"), ""),
        (project, "roles/compute.serviceAgent", google.format(1, "gcp-sa-made-up"), ""),
        (REGISTRY, "roles/artifactregistry.reader", "allUsers", ""),
        (next(iter(wanted))[:3] + ("request.time < x",)),
    ):
        assert sort_out(wanted | {bad}, wanted, numbers, set())[1] == [line(bad)], bad
        assert sort_out(wanted | {bad}, wanted, numbers, {line(bad)})[1:3] == ([], []), bad
        assert sort_out(wanted, wanted, numbers, {line(bad)})[2] == [line(bad)], bad
    for gone in wanted:
        assert sort_out(wanted - {gone}, wanted, numbers, set())[0] == [line(gone)], gone
    good = dict(rule, name="x/providers/publish", state="ACTIVE")
    assert not rule_differences([good], rule)
    for wrong in ({"disabled": True}, {"state": "DELETED"}, {"name": "x/providers/other"},
                  {"attributeCondition": rule["attributeCondition"] + " "}, {"attributeMapping": {}},
                  {"oidc": {**rule["oidc"], "jwksJson": "{}"}}, {"oidc": {**rule["oidc"], "allowedAudiences": ["x"]}}):
        assert rule_differences([{**good, **wrong}], rule), wrong
    assert rule_differences([], rule) and rule_differences([good, good], rule)
    whole_run(wanted, good)
    crashes()
    print("The comparison notices every made-up difference.")


def whole_run(wanted, rule):
    """Run everything against made-up answers from Google, and check the exit code and the listed changes."""
    global gcloud
    real, run, output = gcloud, subprocess.run, sys.stdout

    def policy(place):
        return {"bindings": [{"role": role, "members": [who]} for where, role, who, _ in wanted if where == place]}

    projects = projects_here()
    entry = {"timestamp": "2026-01-02T03:04:05.6Z", "protoPayload": {
        "methodName": "made.up.SetIamPolicy", "resourceName": REGISTRY,
        "authenticationInfo": {"principalEmail": "someone@example.com"}}}
    refused = {**entry, "protoPayload": {**entry["protoPayload"], "status": {"code": 7}}}
    row = "\n  2026-01-02T03:04  SetIamPolicy  someone@example.com  workloads"
    # The first line whose words are all in the command gives the answer.
    answers = [
        ("projects describe", {"parent": {"type": "folder", "id": "1"}}),
        ("projects list", [{"projectId": name, "projectNumber": "1"} for name in projects]),
        *((f"get-ancestors-iam-policy {name}", [{"type": "project", "id": name, "policy": policy("projects/" + name)}])
          for name in (*projects, MANAGEMENT)),
        (f"service-accounts list --project={MANAGEMENT}", [{"email": PUBLISHER}]),
        ("service-accounts get-iam-policy", policy(f"projects/{MANAGEMENT}/serviceAccounts/{PUBLISHER}")),
        ("repositories get-iam-policy", policy(REGISTRY)),
        ("repositories describe", {"dockerConfig": {"immutableTags": True}}),
        (f"providers list --workload-identity-pool={IMAGES}", [rule]),
        ("providers list", [{"name": "bootstrap", "disabled": True}]),
        ("workload-identity-pools list", [{"name": "x/" + IMAGES, "state": "ACTIVE"}, {"name": "x/other"}]),
        ("workload-identity-pools get-iam-policy", {}),
        (f"logging read {CHANGES} --freshness=30d --project={MANAGEMENT}", [entry, entry, refused]),
        ("", []),
    ]
    first = projects[0]
    known = {f'{POOLS}/other  login  {{"disabled": true, "name": "bootstrap"}}', f'{POOLS}/other  login  {{"name": "x/other"}}'}
    stranger = {"role": "roles/owner", "members": ["user:someone@example.com"]}

    def with_more(kind, name, *more):
        """Return the first project's answer with more access at one level."""
        own = {"type": "project", "id": first, "policy": policy("projects/" + first)}
        if kind == "project":
            own["policy"]["bindings"] += more
            return f"get-ancestors-iam-policy {first}", [own]
        return f"get-ancestors-iam-policy {first}", [own, {"type": kind, "id": name, "policy": {"bindings": [*more]}}]

    limited = [dict(row, condition={"expression": "x"}) for row in policy("projects/" + first)["bindings"]]
    joined = [dict(row, members=[*row["members"], "allUsers"]) for row in policy("projects/" + first)["bindings"]]
    for title, code, listed, *different in (
        ("the same", 0, known),
        ("a login that is not on the list", 1, set()),
        ("a line on the list that is gone", 1, known | {"x"}),
        ("a login switched on", 1, known, ("--workload-identity-pool=other", [{"name": "bootstrap"}])),
        ("a downloaded key", 1, known, ("keys list", [{}])),
        ("tags that can move", 1, known, ("repositories describe", {})),
        ("no pools", 1, known, ("workload-identity-pools list", [])),
        ("the pool switched off", 1, known, ("workload-identity-pools list", [
            {"name": "x/" + IMAGES, "state": "ACTIVE", "disabled": True}, {"name": "x/other"}])),
        ("the pool deleted", 1, known, ("workload-identity-pools list", [
            {"name": "x/" + IMAGES, "state": "DELETED"}, {"name": "x/other"}])),
        ("the publisher switched off", 1, known, (f"service-accounts list --project={MANAGEMENT}", [
            {"email": PUBLISHER, "disabled": True}])),
        ("no publish rule", 1, known, ("--workload-identity-pool=" + IMAGES, [])),
        ("no grants on a project", 1, known, (f"get-ancestors-iam-policy {first}", [])),
        ("a stranger on a project", 1, known, with_more("project", first, stranger)),
        ("a stranger on the folder", 1, known, with_more("folder", "1", stranger)),
        ("a stranger on the organization", 1, known, with_more("organization", "1", stranger)),
        ("a stranger on a pool", 1, known, ("workload-identity-pools get-iam-policy", {"bindings": [stranger]})),
        ("a stranger next to a wanted member", 1, known, with_more("project", first, *joined)),
        ("a limit on a wanted grant", 1, known, (f"get-ancestors-iam-policy {first}", [
            {"type": "project", "id": first, "policy": {"bindings": limited}}])),
        ("a missing project", 2, known, ("projects list", [])),
        ("projects that are not in a folder", 2, known, ("projects describe", {"parent": {"type": "organization"}})),
        ("half an answer", 2, known, ("get-ancestors-iam-policy", [{}])),
    ):
        def gcloud(*args):
            return next(answer for words, answer in (*different, *answers) if words in " ".join(args))
        printed = sys.stdout = sys.stderr = io.StringIO()
        try:
            result = main(listed)
        except SystemExit as error:
            result = error.code
        finally:
            sys.stdout, sys.stderr = output, sys.__stderr__
        assert result == code, f"{title}: exit {result}"
        assert code == 2 or f": 2{row}{row}  (refused)\n" in printed.getvalue(), f"{title}: the changes are not listed"
    gcloud = real
    for text, code in (("", 0), ("null", 0), ("not JSON", 0), ("[]", 1)):
        subprocess.run = lambda *_, **__: subprocess.CompletedProcess([], code, text, "")
        sys.stderr = io.StringIO()
        try:
            gcloud("x")
        except SystemExit as error:
            assert error.code == 2
        else:
            raise AssertionError(f"took {text!r} with exit code {code} for an answer")
        finally:
            subprocess.run, sys.stderr = run, sys.__stderr__


def crashes():
    """Crash a copy of this script while it loads and while it runs. Neither copy gets as far as gcloud."""
    crash = "raise RuntimeError('made up')"
    for broken in (crash, "def problems(_): " + crash):
        with tempfile.TemporaryDirectory() as temporary:
            for name, more in (("compare.py", ""), ("check.py", "\n" + broken)):
                (Path(temporary) / name).write_text((ROOT / "scripts" / name).read_text() + more)
            done = subprocess.run([sys.executable, Path(temporary) / "compare.py"], capture_output=True, text=True)
        assert done.returncode == 2 and "no answer" in done.stderr and "made up" in done.stderr, done


def main(known):
    try:
        return int(bool(compare(known)))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        stop(f"Google's answer was not as expected ({error!r})")


def command():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--known", type=Path)
    cli.add_argument("--self-test", action="store_true")
    args = cli.parse_args()
    if broken := check.problems(ROOT):
        stop("fix the files first\n" + "\n".join(broken))
    if args.self_test:
        try:
            sys.exit(self_test())
        except Exception:  # not left to the handler at the end, which is one of the things tested
            sys.exit(traceback.format_exc())
    try:
        listed = [row.strip() for row in args.known.read_text().splitlines()] if args.known else []
    except (OSError, ValueError) as error:
        stop(f"could not read the private list ({error})")
    sys.exit(main({row for row in listed if row and row[0] != "#"}))


if __name__ == "__main__":
    try:
        command()
    except Exception:  # Python would exit 1, "something differs". stop() and Ctrl-C pass by, and never exit 1.
        traceback.print_exc()
        stop("this script crashed")
