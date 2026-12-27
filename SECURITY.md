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

Every pull request, from a fork too, runs the app checks of the shared PR
workflow of catenahq/contracts through `.github/workflows/ci.yml`, before a
person reviews it: the app checker, the swarm loader, scanctl on the
app's images (a fixable high or critical vulnerability
or an image secret that the change adds fails), image provenance (a source repository at least a year old with three
releases, or three tags when it publishes no release, else for a Docker Hub image its Docker Hub repository registered at
least a year ago with three pushed tags; the year of age is asked of a pull request from a fork only; an image the
repository builds itself is listed as its own) and ClamAV over each image's files. The jobs hold
`contents: read` and pass pull-request text to scripts through environment
variables. An app is tagged only when the app tests passed on the pull request
merged as its commit.

A pull request from a fork never reaches a job that holds a secret. After the
app checks pass it, `.github/workflows/adopt-fork.yml` copies the files of
exactly one app onto a branch of this repository through the API, as data: it
checks out and runs nothing of the fork, and refuses links, submodules, files
over 1 MB, paths outside the app and a change to more than one app. A maintainer
reads that branch before opening a pull request from it, because its app tests
run the app, and its `test.yml` steps as root, on a disposable runner.

Vulnerabilities in the upstream applications the templates deploy
belong upstream; we track and ship the fixed versions.
