# Security policy

Email **security@catena.run** (see the full policy in
[catenahq/catena-ce SECURITY.md](https://github.com/catenahq/catena-ce/blob/HEAD/SECURITY.md)).

Scope for THIS repository: the per-template card files (`blueprints/<id>/app.json`),
the hand-edited stack files (`blueprints/<id>/services.yml`, `x-catena.yml` and
`hooks/`) and the packed `blueprints/<id>/docker-compose.yml` a host deploys, the
render pipeline (`build/render.py`), and the catalog document
`build/catalog.py` prints. A host fetches a blueprint folder at
a tag, and the ops tooling and the bench run `build/catalog.py`. A compose change that
weakens a template's isolation (network exposure, dropped auth labels,
privileged mounts) is squarely in scope.

Every pull request, from a fork too, and every commit pushed to `main` runs
`.github/workflows/app-ci.yml`'s checks (a pull request before a person reviews
it, a commit of `main` through `.github/workflows/app-main.yml`): the app checker, the swarm loader, scanctl on the
app's images (a fixable high or critical vulnerability
or an image secret that the change adds fails), image provenance (a source repository at least a year old with three
releases, or three tags when it publishes no release, else for a Docker Hub image its Docker Hub repository registered at
least a year ago with three pushed tags; the year of age is asked of a pull request from a fork only; an image the
repository builds itself is listed as its own) and ClamAV over each image's files. The workflow holds
`contents: read` only and passes pull-request text to scripts through
environment variables. A push to `main` sends only its commits that passed
these checks to the app tests, and an app is tagged only when they passed at
the commit that last changed it.

A pull request from a fork never reaches a runner that holds a secret. After
`app-ci` passes it, `.github/workflows/adopt-fork.yml` copies the files of
exactly one app onto a branch of this repository through the API, as data: it
checks out and runs nothing of the fork, and refuses links, submodules, files
over 1 MB, paths outside the app and a change to more than one app. The app tests
then run that branch's app, and the fork's `test.yml` steps as root, on a fresh
GitHub-hosted runner (`.github/workflows/app-tests.yml`). The job that runs them
holds a read-only token and no secret: the Docker Hub login reaches no `adopt/`
branch, and the run's S3 keys, certificate authority and Keycloak password are
made in the job. The harness (catena-admin `payload/engines/apptest`) fails a
`test.yml` step that names a container or a volume outside the app's stack, and
refuses the app's containers every new outbound connection the block's `egress`
does not allow. It proves that the app works, not that it is harmless: an app
granted the Docker socket or the host network holds the runner while it runs,
and app-review is the check of what an app is granted. The hosts a pull request
adds to the block are listed in the test result for review.

Vulnerabilities in the upstream applications the templates deploy
belong upstream; we track and ship the fixed versions.
