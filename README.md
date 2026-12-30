# Platform access

What each cluster's machines may do in Google Cloud, and who may upload service images. One folder for each environment, and one for the images they share.

| Folder | What it grants |
|---|---|
| [dev](dev/nodes.yaml), [staging](staging/nodes.yaml), [prod](prod/nodes.yaml) | The cluster's machines may send logs and metrics, and read images stored in their own project. No images are stored there today |
| [images](images) | The machines may download service images. Hello World's publish workflow, at one exact commit, may upload them |

**Being set up.** These files describe access that already exists, and the comparison below checks that they match. No cluster applies them yet, and the account that will apply them does not exist. Everything here about applying or removing access, and about that account, describes what comes next.

## Change access

A merge here changes nothing by itself. An administrator applies one folder at a time, dev first.

1. **Open a pull request.** The check allows only the grants and files listed in [scripts/check.py](scripts/check.py). To allow something new, change that list in an earlier pull request. The check refuses a pull request that changes an access file together with anything in `scripts/` or `.github/`.
2. **Compare** from the merged commit: `python3 scripts/compare.py --known FILE`. It should show only the change you want. It runs with your own Google login, so read every change to `scripts/` before you run it. It needs Python 3 with PyYAML, and the gcloud command.
3. **Apply that exact commit** to one folder: sync the Argo CD application `access-dev`, `access-staging`, `access-prod` or `access-images` on the management cluster. Use only a commit that is on `main`. Argo CD does not check this, so check first: `git merge-base --is-ancestor COMMIT origin/main`.
4. **Compare again.** It reads Google Cloud. Argo CD and Config Connector can both say Ready while a grant is missing.

**A grant cannot be edited.** Add one with a new name and remove the old one, in three pull requests: add the new name to the list in `scripts/check.py`, change the files, then take the old name off the list. The names of the grants in `dev`, `staging` and `prod` are fixed, because [platform-management](https://github.com/platform-factory/platform-management) will look for them when it installs a cluster.

**Removing a file does not remove access.** That is on purpose, so a mistake cannot stop the machines from downloading images. After the merge, an administrator deletes the object on the management cluster first, and then the grant in Google Cloud. The comparison lists the grant as extra until it is gone from Google Cloud. It does not look at the cluster.

**A new version of the publish workflow** has a new commit. It goes in [images/publish.yaml](images/publish.yaml) and in the [Hello World workflow](https://github.com/platform-factory/hello-world/blob/main/.github/workflows/publish.yml) that calls it. Change the rule first. Publishing fails for as long as the two differ. If the management cluster cannot apply the rule, an administrator can set it from the merged file. `MANAGEMENT_PROJECT` is your management project's ID:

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
- **The management cluster's own access.** That belongs in [platform-bootstrap](https://github.com/platform-factory/platform-bootstrap/tree/main/management).
- **The things access is granted on.** The machine accounts are made with each cluster. The `workloads` registry, the `pf-image-publisher` account and the `pf-images` pool were made by hand.

## Limits

- The account that applies these files can change who may upload images, so it can affect what production runs.
- Its separate identity limits mistakes. It does not contain a takeover: whoever controls the management cluster, or Argo CD there, controls every identity on it.
- The comparison sees one moment, and only when a person runs it. It does not read everything, such as access set on one single subnet, bucket or other registry, the billing account, or what a custom role allows. It prints the full list each time.

## Use your own copy

Change the six values at the top of [scripts/check.py](scripts/check.py), and the same values in the files. The check then lists the files that still have our values. Put the commit of your own copy of [platform-workflows](https://github.com/platform-factory/platform-workflows) in the publish rule. Push this first version straight to your `main`, because the check there still has our values and would refuse yours in a pull request.

Then run the comparison without `--known`. It prints all access that is not in these files. Read each line, and save the ones you accept as your private file.
