[← Programarr](../README.md)

# Development

The Docker build uses Python 3.13 and Node.js 22. Run all commands from the root of the repository unless noted.

[Run a checkout](#run-a-checkout) · [Tests](#tests) · [Demo and web app](#demo-and-web-app) · [API types](#api-types) · [Releases](#releases)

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

The browser test starts its own demo. It needs Chrome or Playwright's Chromium, and a built web app:

```sh
npm --prefix frontend run build
python tests/e2e/run_e2e.py
```

The build goes to `app/web/dist`, which FastAPI serves.

On every pull request, the **Checks** workflow in GitHub Actions runs the Python tests, checks that the generated
TypeScript types are current, and builds the web app. The browser test runs only locally.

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
