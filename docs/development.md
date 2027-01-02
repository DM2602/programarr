[← Programarr](../README.md)

# Development

The Docker build uses Python 3.13 and Node.js 22. Run all commands from the root of the repository unless noted.

[Run a checkout](#run-a-checkout) · [Tests](#tests) · [Pinned images](#pinned-images) · [Demo and web app](#demo-and-web-app) · [API types](#api-types) · [Releases](#releases)

## Run a checkout

Builds the image from your checkout and uses your `.env`:

```sh
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

## Tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

`python -m tests.integration.simulated` runs Programarr against services that answer wrongly: with nothing, too little,
half an answer, or something else. `tests/integration/failure.py` does the same with real services. It deletes
exclusions and moves media folders, so it only starts on a test stack. The head of the file lists what it needs.

The browser test starts its own demo. It needs Chrome or Playwright's Chromium, and a built web app:

```sh
npm --prefix frontend run build
python tests/e2e/run_e2e.py
```

The build goes to `app/web/dist`, which FastAPI serves.

On every pull request and every push to `main`, the **Checks** workflow in GitHub Actions runs the Python tests, checks
that the generated TypeScript types are current, builds the web app, and fails on a known high or critical vulnerability
in the packages the web app ships (`npm audit --omit=dev`). The browser test runs only locally.

## Pinned images

`Dockerfile` pins both base images by digest and `docker-compose.yml` pins FlareSolverr to a release.
[Dependabot](../.github/dependabot.yml) proposes newer ones each week; Python stays on 3.13 and Node.js on 22 until
changed by hand. Merge these pull requests: a pinned image gets no security updates by itself. **Checks** does not build
the image, so run `docker build .` for a change to `Dockerfile`.

## Demo and web app

The demo simulates a Plex library and all services on `http://127.0.0.1:8796`. It creates the `demo-data/` folder
anew each time.

```sh
python -m tests.demo
```

For work on the web app, run Vite in a second terminal. It listens on port 5173 and passes API calls and images on to
the demo.

```sh
cd frontend
npm ci
npm run dev
```

## API types

After a change to the API, write the OpenAPI document and the TypeScript types again:

```sh
python -m app.openapi > frontend/openapi.json
npm --prefix frontend run types
```

## Releases

- A stable tag such as `v0.2.0` starts **Publish container** in GitHub Actions. It publishes the image for that
  version and moves `latest` to the highest stable version on GHCR.
- In the Actions tab, **Publish container** can also build an existing tag. **Refresh the latest container tag from
  published images** only moves `latest`, without a build.
