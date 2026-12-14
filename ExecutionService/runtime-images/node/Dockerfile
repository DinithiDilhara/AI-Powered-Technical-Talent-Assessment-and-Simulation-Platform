# Supply a reviewed, fully qualified Node.js base-image digest; no tag fallback.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_IMAGE

# This is trusted build validation. Candidate files never enter the image build.
RUN ["/usr/local/bin/node", "--no-addons", "-e", "const base=process.env.BASE_IMAGE||''; const name=base.split('@')[0]; if(!/^[^@\\s]+@sha256:[0-9a-f]{64}$/.test(base)||!name.includes('/')||name.slice(name.indexOf('/')+1).includes(':')) throw Error('BASE_IMAGE must be a fully qualified digest reference without a tag'); if(process.versions.node.split('.')[0]!=='22') throw Error('Node.js 22 is required');"]

# The v2 worker invokes Node directly and supports no package-install operation.
# Remove inherited package managers and their vulnerable transitive dependencies.
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack /opt/yarn-v* \
    && rm -f /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /usr/local/bin/yarn /usr/local/bin/yarnpkg

ENV HOME=/tmp
WORKDIR /
USER 65533:65533
ENTRYPOINT []
CMD ["/usr/local/bin/node", "--version"]
