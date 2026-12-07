# Nightshift sandbox image for Node.js repos.
# The sandbox root filesystem is read-only at run time, so anything that needs
# writing to system paths (like corepack's pnpm/yarn shims) happens here.
FROM node:22-slim

RUN corepack enable \
 && npm config set update-notifier false --location=global \
 && npm config set fund false --location=global \
 && npm config set audit false --location=global

USER node
WORKDIR /workspace
