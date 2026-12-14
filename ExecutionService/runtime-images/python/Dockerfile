# Supply a reviewed, fully qualified Python base-image digest; no tag fallback.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_IMAGE

# This is trusted build validation. Candidate files never enter the image build.
RUN ["/usr/local/bin/python", "-E", "-s", "-S", "-B", "-c", "import os,re,sys; base=os.environ.get('BASE_IMAGE',''); name=base.split('@')[0]; assert re.fullmatch(r'[^@\\s]+@sha256:[0-9a-f]{64}',base) and '/' in name and ':' not in name.split('/',1)[1], 'BASE_IMAGE must be a fully qualified digest reference without a tag'; assert sys.version_info[:2] == (3,12), 'Python 3.12 is required'"]

ENV HOME=/tmp
WORKDIR /
USER 65533:65533
ENTRYPOINT []
CMD ["/usr/local/bin/python", "--version"]
