# Platform access

What each cluster's machines may do in Google Cloud, and who may upload service images. One folder for each environment, and one for the images they share.

| Folder | What it grants |
|---|---|
| [dev](dev/nodes.yaml), [staging](staging/nodes.yaml), [prod](prod/nodes.yaml) | The cluster's machines may send logs and metrics, and read images stored in their own project. No images are stored there today |
| [sharednp](sharednp/nodes.yaml), [sharedprd](sharedprd/nodes.yaml) | The same, for the two [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md) |
| [images](images) | The machines may download service images. The repositories listed there may upload them, each only through a publish workflow at one exact commit |

The management cluster applies these files with Config Connector, a controller that makes Google Cloud match files in Kubernetes. It does this in its own namespace, `platform-access`, and as its own Google identity, `pf-platform-access`, which has no downloadable key. [platform-bootstrap](https://github.com/platform-factory/platform-bootstrap/tree/main/management#owner-only-access) creates that identity. [platform-management](https://github.com/platform-factory/platform-management) sets up the namespace and the Argo CD applications.

## Change access

A merge here changes nothing by itself. An administrator applies one folder at a time, at an exact commit, dev first.

1. **Open a pull request.** The check allows only the grants and files listed in [scripts/check.py](scripts/check.py). To allow something new, change that list in an earlier pull request. The check refuses a pull request that changes an access file together with anything in `scripts/` or `.github/`.
2. **Compare** from the merged commit: `python3 scripts/compare.py --known FILE`. It should show only the change you want. It runs with your own Google login, so read every change to `scripts/` before you run it. It needs Python 3 with PyYAML, and the gcloud command.
3. **Apply that exact commit** to one folder on the management cluster. Check that the commit is on `main` with `git merge-base --is-ancestor COMMIT origin/main`. Argo CD does not check this. Sync `access-<folder>` for an environment (`dev`, `staging`, `prod`, `sharednp` or `sharedprd`). For the shared `images` folder, [check project ownership](#add-an-environment) before syncing `access-images`.
4. **Compare again.** It reads Google Cloud. Argo CD and Config Connector can both say Ready while a grant is missing.

**A grant cannot be edited.** Add one with a new name and remove the old one, in three pull requests: add the new name to the list in `scripts/check.py`, change the files, then take the old name off the list. The names of the grants in an environment's folder are fixed, because [platform-management](https://github.com/platform-factory/platform-management) looks for them when it installs a cluster.

**Removing a file does not remove access.** That is on purpose, so a mistake cannot stop the machines from downloading images. After the merge, an administrator deletes the object on the management cluster first, and then the grant in Google Cloud. The comparison lists the grant as extra until it is gone from Google Cloud. It does not look at the cluster.

## Add an environment

This is one of the steps in [platform-management](https://github.com/platform-factory/platform-management#add-an-environment), and takes two pull requests:

1. Add a line to `ENVIRONMENTS` at the end of the list in [scripts/check.py](scripts/check.py): the folder, and the domains that get a project there.
2. Copy `staging/nodes.yaml` to the new folder, and add a copy of `staging-image-pull` to [images/pull.yaml](images/pull.yaml). Replace `staging` with the folder everywhere in both.

Run the comparison before starting. It reports "not found" between the first merge and project creation.

**Reviewing an image grant and applying it are separate steps.** Before [activation](https://github.com/platform-factory/platform-management#activation), sync only the new environment's `access-<folder>` and `network-<folder>` applications. Wait for the writer to create the project and node service account.

**Before syncing `access-images`**, verify in Google Cloud that each platform project receiving a registry grant is in your folder and that the named node service account belongs to it. A matching project ID alone cannot prove ownership. The sync applies the entire `images` folder, including pull grants for other environments and the publishing rule. Defer it if any identity is unverified. After sync, check the grants and confirm the new nodes can pull the intended image.

## Let a service publish its image

Google knows a repository by its number, not its name: `gh api repos/OWNER/NAME --jq .id`. This takes two pull requests:

1. Add the name and number to `PUBLISHING` in [scripts/check.py](scripts/check.py), under `publish-service.yml`.
2. In [images/publish.yaml](images/publish.yaml), add a copy of an existing `NAME-publisher` object, and add the number to the rule at the end. The check prints the exact rule it expects.

Then [verify the registry grants](#add-an-environment) and sync `access-images`. Services that use the same workflow share one part of the rule, so a mistake there stops all of them from publishing. To take the right away again, do step 2 first, then step 1.

## Change a publish workflow

A new version of a workflow has a new commit. It goes in [images/publish.yaml](images/publish.yaml) and in the workflow of every repository that calls it, such as [Hello World's](https://github.com/platform-factory/hello-world/blob/main/.github/workflows/publish.yml). Change and sync the rule first. Publishing fails for as long as the two differ. If the management cluster cannot apply the rule, an administrator can set it from the merged file. `MANAGEMENT_PROJECT` is your management project's ID:

```sh
condition=$(python3 scripts/check.py --publish-condition) &&
  gcloud iam workload-identity-pools providers update-oidc publish --project="$MANAGEMENT_PROJECT" \
    --workload-identity-pool=pf-images --location=global --attribute-condition="$condition"
```

## What the comparison reads

- All access from the organization down to the management project and every environment project.
- Every service account in those projects, and their downloaded keys.
- The `workloads` image registry: its grants, and that image tags cannot be moved.
- GitHub's logins in the management project, and every setting of the publish rule.
- Who changed image publishing, those logins or access to the management project in the last 30 days, because a change that was put back leaves no other trace. Nothing else that was put back is listed, such as a change to an environment project, the folder, the organization or another service account.

Much of what exists belongs somewhere else, such as the management cluster's own access. Keep those lines in a private file outside this folder, and pass it with `--known`. Apart from Google's own service accounts, any other line fails the comparison. So does a line in the file that is no longer true. Your login must be able to read access up to the organization.

## What is not here

- **Grants for teams**, because this repository is public. [platform-management](https://github.com/platform-factory/platform-management) makes those from private settings. It also makes the short-lived grant that installs a new cluster.
- **Networks**, and production's public address. Those are in [platform-network](https://github.com/platform-factory/platform-network).
- **The management cluster's own access.** That belongs in [platform-bootstrap](https://github.com/platform-factory/platform-bootstrap/tree/main/management).
- **The things access is granted on.** The machine accounts are made with each cluster. The `workloads` registry, the `pf-image-publisher` account, the `pf-images` pool and its `publish` provider (the publish rule) were made by hand. `pf-platform-access` can change that provider, but it cannot create any of the four.

## Limits

- `pf-platform-access` can give or take away the two machine roles in the environment projects, for any account. It can also change who may upload and download service images, so it can affect what production runs.
- This separate identity limits mistakes. It does not contain a takeover: whoever controls the management cluster, or Argo CD there, controls every identity on it.
- The comparison sees one moment, and only when a person runs it. It does not read everything, such as access set on one single subnet, bucket or other registry, the billing account, or what a custom role allows. It prints the full list each time.

## Use your own copy

Change the values at the top of [scripts/check.py](scripts/check.py), and the same values in the files. The check then lists the files that still have our values. Put the commit of your own copy of [platform-workflows](https://github.com/platform-factory/platform-workflows) in the publish rule. Push this first version straight to your `main`, because the check there still has our values and would refuse yours in a pull request.

Create the registry, the publisher account, the pool and its `publish` provider by hand before the owner runs [management/admin](https://github.com/platform-factory/platform-bootstrap/blob/main/management/README.md#owner-only-access). [Verify project ownership](#add-an-environment) before syncing `access-images`. [Restrict publication](https://github.com/platform-factory/platform-workflows#restrict-publication) describes them.

Then run the comparison without `--known`. It prints all access that is not in these files. Read each line, and save the ones you accept as your private file.
