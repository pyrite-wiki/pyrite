- The demo deployment follows `main`; a demo server set up from `dev` moves over
  with the printed checkout command. Run `deploy/demo/update.sh` again afterwards
  to redeploy (#3014).
- `deploy/demo/update.sh <tag>` no longer moves a server back to an older tag. To
  roll back, run the printed checkout command, then
  `docker compose -f deploy/demo/docker-compose.yml up -d --build` (#3008).
