# Platform access

This repository defines what each cluster's machines can do in Google Cloud, and who can upload service images. It has one folder for each environment, and one for the images that they share.

The following table lists what each folder grants:

| Folder | What it grants |
|---|---|
| [`dev`](dev/nodes.yaml), [`staging`](staging/nodes.yaml), [`prod`](prod/nodes.yaml) | The cluster's machines can send logs and metrics, and read images stored in their own project. Those projects don't store any images today. |
| [`sharednp`](sharednp/nodes.yaml), [`sharedprd`](sharedprd/nodes.yaml) | The same access, for the two [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md). |
| [`images`](images) | The machines can download service images. So can the image scanner in the clusters listed there, to look for known flaws. In development, a signature checker on trial can download them too, to read the signed build record stored with each image. The repositories listed there can upload them, each only through a publish workflow at one exact commit. |

The management cluster applies these files with Config Connector, a controller that makes Google Cloud match files in Kubernetes. It does this in its own namespace, `platform-access`, and as its own Google identity, `pf-platform-access`, which has no downloadable key. [`platform-bootstrap`](https://github.com/platform-factory/platform-bootstrap/tree/main/management#owner-only-access) creates that identity. [`platform-management`](https://github.com/platform-factory/platform-management) sets up the namespace and the Argo CD applications.

## Change access

A merge here changes nothing by itself. An administrator applies one folder at a time, at an exact commit, starting with `dev`.

The comparison in these steps needs Python 3 with PyYAML, and the `gcloud` command. It runs with your own Google login, so read every change to `scripts/` before you run it.

1. Open a pull request. The check allows only the grants and files listed in [`scripts/check.py`](scripts/check.py). To allow something new, change that list in an earlier pull request. The check refuses a pull request that changes an access file together with anything in `scripts/` or `.github/`.
2. After the merge, compare the files with Google Cloud from the merged commit:

   ```bash
   python3 scripts/compare.py --known FILE
   ```

   Replace `FILE` with the path to your private list of access that belongs somewhere else. For more information, see the [What the comparison reads](#what-the-comparison-reads) section of this page.

   The comparison should show only the change that you want.
3. Check that the commit is on `main`, because Argo CD doesn't check this:

   ```bash
   git merge-base --is-ancestor COMMIT origin/main
   ```

   Replace `COMMIT` with the merged commit.
4. For the shared `images` folder only, [check project ownership](#add-an-environment).
5. On the management cluster, sync one folder's Argo CD application at that exact commit. For an environment, sync `access-FOLDER`, where `FOLDER` is `dev`, `staging`, `prod`, `sharednp`, or `sharedprd`. For the `images` folder, sync `access-images`.
6. Run the comparison again. It reads Google Cloud. Argo CD and Config Connector can both say `Ready` while a grant is missing.

### Replace a grant

Config Connector can't edit a grant. Instead, add one with a new name and remove the old one, in three pull requests:

1. Add the new name to the list in `scripts/check.py`.
2. Change the files.
3. Take the old name off the list.

The names of the grants in an environment's folder are fixed, because [`platform-management`](https://github.com/platform-factory/platform-management) looks for them when it installs a cluster.

### Remove a grant

> **Caution:** Removing a file doesn't remove access. That's on purpose, so a mistake can't stop the machines from downloading images.

After the merge, an administrator does the following, in this order:

1. On the management cluster, delete the object.
2. In Google Cloud, delete the grant.

The comparison lists the grant as extra until it's gone from Google Cloud. It doesn't look at the cluster.

## Add an environment

This is one of the steps in [Add an environment in `platform-management`](https://github.com/platform-factory/platform-management#add-an-environment).

Before you start, run the comparison. Between the first merge and project creation, it reports `not found`.

Adding the files takes two pull requests:

1. In [`scripts/check.py`](scripts/check.py), add a line at the end of the `ENVIRONMENTS` list with the folder, and the domains that get a project there.
2. Add the environment's files:
   1. Copy `staging/nodes.yaml` to the new folder.
   2. In [`images/pull.yaml`](images/pull.yaml), add a copy of `staging-image-pull`.
   3. In both copies, replace `staging` with the folder everywhere.

Reviewing an image grant and applying it are separate steps. Before [activation](https://github.com/platform-factory/platform-management#activation), sync only the new environment's `access-FOLDER` and `network-FOLDER` applications, where `FOLDER` is the environment's folder. Wait for the writer, the `platform-management` job that declares the projects and the cluster, to create the project and node service account.

> **Warning:** Don't sync `access-images` until you verify project ownership. A matching project ID alone can't prove ownership. The sync applies the entire `images` folder, including pull grants for other environments and the publishing rule.

To apply the image grants, do the following:

1. In Google Cloud, verify that each platform project receiving a registry grant is in your folder, and that the named node service account belongs to it. If any identity is unverified, defer the sync.
2. Sync `access-images`.
3. Check the grants.
4. Confirm that the new nodes can pull the intended image.

### Let the image scanner download images

The [image scanner](https://github.com/platform-factory/platform-config/tree/main/fleet/trivy) is optional. It has its own identity, separate from the machines', so its access can stop at downloading service images.

The scanner's grant names the environment's platform project by its number, so add it after that project exists:

1. In [`scripts/check.py`](scripts/check.py), add the folder and the project's number to `SCANNING`.
2. In a second pull request, add a copy of `staging-image-scan` to [`images/pull.yaml`](images/pull.yaml). Replace `staging` with the folder everywhere, and the project number with the new one.
3. [Verify project ownership](#add-an-environment), and then sync `access-images`.

## Let a service publish its image

Google knows a repository by its number, not its name. Get the number:

```bash
gh api repos/OWNER/NAME --jq .id
```

Replace the following:

- `OWNER`: the GitHub organization or user that owns the repository
- `NAME`: the name of the repository

Allowing the repository to publish takes two pull requests:

1. In [`scripts/check.py`](scripts/check.py), add the name and number to `PUBLISHING`, under `publish-service.yml`.
2. In [`images/publish.yaml`](images/publish.yaml), add a copy of an existing `NAME-publisher` object, and add the number to the rule at the end. The check prints the exact rule that it expects.

After both merges, [verify the registry grants](#add-an-environment), and then sync `access-images`. Services that use the same workflow share one part of the rule, so a mistake there stops all of them from publishing.

To remove the repository's right to publish, undo step 2 first, and then step 1.

## Change a publish workflow

A new version of a workflow has a new commit. That commit goes in two places: in [`images/publish.yaml`](images/publish.yaml), and in the workflow of every repository that calls it, such as [Hello World's publish workflow](https://github.com/platform-factory/hello-world/blob/main/.github/workflows/publish.yml). Change and sync the rule first. Publishing fails for as long as the two differ.

If the management cluster can't apply the rule, an administrator can set it from the merged file. In the following command, `MANAGEMENT_PROJECT` is a shell variable that holds your management project's ID:

```bash
condition=$(python3 scripts/check.py --publish-condition) &&
  gcloud iam workload-identity-pools providers update-oidc publish --project="$MANAGEMENT_PROJECT" \
    --workload-identity-pool=pf-images --location=global --attribute-condition="$condition"
```

## What the comparison reads

The comparison reads the following:

- All access from the organization down to the management project and every environment project.
- Every service account in those projects, and their downloaded keys.
- The `workloads` image registry: its grants, and that image tags can't be moved.
- GitHub's logins in the management project, and every setting of the publish rule.
- Who changed image publishing, those logins, or access to the management project in the last 30 days, because a change that was put back leaves no other trace. The comparison doesn't list anything else that was put back, such as a change to an environment project, the folder, the organization, or another service account.

Your login must be able to read access up to the organization.

Much of what exists belongs somewhere else, such as the management cluster's own access. Keep those lines in a private file outside this folder, and pass it with `--known`. Apart from Google's own service accounts, any other line fails the comparison. So does a line in the file that's no longer true.

## Items outside this repository

This repository doesn't contain the following:

- **Grants for teams.** This repository is public, so [`platform-management`](https://github.com/platform-factory/platform-management) makes those from private settings. It also makes the short-lived grant that installs a new cluster.
- **Networks and production's public address.** Those are in [`platform-network`](https://github.com/platform-factory/platform-network).
- **The management cluster's own access.** That belongs in [`platform-bootstrap`](https://github.com/platform-factory/platform-bootstrap/tree/main/management).
- **The things that access is granted on.** The machine accounts are made with each cluster. An image scanner or a signature checker has no Google account. Its grant names its account in Kubernetes. Four things were made by hand: the `workloads` registry, the `pf-image-publisher` account, the `pf-images` pool, and the pool's `publish` provider, which holds the publish rule. `pf-platform-access` can change that provider, but it can't create any of the four.

## Limits

This design has the following limits:

- `pf-platform-access` can give or take away the two machine roles in the environment projects, for any account. It can also change who can upload and download service images, so it can affect what production runs.
- This separate identity limits mistakes. It doesn't contain a takeover: whoever controls the management cluster, or Argo CD there, controls every identity on it.
- The comparison covers one moment, and only when a person runs it. It doesn't read everything. For example, it doesn't read the billing account, what a custom role allows, or access set on one single subnet, bucket, or other registry. Each time, it prints the full list of what it doesn't read.

## Use your own copy

To set up your own copy, do the following:

1. Change the values at the top of [`scripts/check.py`](scripts/check.py), and the same values in the files. The check then lists the files that still have our values.
2. Replace the project numbers in `SCANNING`, and in the grants whose names end in `-image-scan`. The check can't catch a wrong number that's in both places, and scans of your service images would fail. Until your projects exist, empty the list and remove those grants.
3. In the publish rule, put the commit of your own copy of [`platform-workflows`](https://github.com/platform-factory/platform-workflows).
4. Push this first version straight to your `main`. The check there still has our values and would refuse yours in a pull request.
5. By hand, create the registry, the publisher account, the pool, and its `publish` provider. Do this before the owner runs [`management/admin`](https://github.com/platform-factory/platform-bootstrap/blob/main/management/README.md#owner-only-access). For more information, see [Restrict publication](https://github.com/platform-factory/platform-workflows#restrict-publication).
6. [Verify project ownership](#add-an-environment), and only then sync `access-images`.
7. Run the comparison without `--known`. It prints all access that isn't in these files.
8. Read each line, and save the ones that you accept as your private file.
