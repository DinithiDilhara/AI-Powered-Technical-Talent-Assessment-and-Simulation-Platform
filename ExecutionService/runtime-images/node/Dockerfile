# Supply a reviewed, fully qualified Node.js base-image digest; no tag fallback.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_IMAGE

# This is trusted build validation. Candidate files never enter the image build.
RUN ["/usr/local/bin/node", "--no-addons", "-e", "const base=process.env.BASE_IMAGE||''; const name=base.split('@')[0]; if(!/^[^@\\s]+@sha256:[0-9a-f]{64}$/.test(base)||!name.includes('/')||name.slice(name.indexOf('/')+1).includes(':')) throw Error('BASE_IMAGE must be a fully qualified digest reference without a tag'); if(process.versions.node.split('.')[0]!=='22') throw Error('Node.js 22 is required');"]

ENV HOME=/tmp
WORKDIR /
USER 65533:65533
ENTRYPOINT []
CMD ["/usr/local/bin/node", "--version"]
