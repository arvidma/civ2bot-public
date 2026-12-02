# vncgrid: one static binary on an empty image, plus noVNC's files so a browser can watch.
#   docker build -t vncgrid vncgrid/
FROM golang:1.24-alpine AS build
WORKDIR /src
COPY . .
RUN CGO_ENABLED=0 go vet ./... && CGO_ENABLED=0 go test ./... \
    && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /vncgrid .

# noVNC (MPL-2.0), unmodified, from Debian's package: unpacked rather than installed, so none of its dependencies
# (websockify, Python, Node.js) come along. -L turns the package's one (relative) symlink into a file.
FROM debian:trixie-slim AS novnc
WORKDIR /tmp/novnc
RUN apt-get update && apt-get download novnc && dpkg-deb -x novnc_*.deb . \
    && cp -rL usr/share/novnc /web && cp usr/share/doc/novnc/copyright /novnc-copyright

FROM scratch
COPY --from=build /vncgrid /vncgrid
COPY --from=novnc /web /web
COPY --from=novnc /novnc-copyright /licenses/novnc
USER 65534:65534
EXPOSE 5900 6080
ENTRYPOINT ["/vncgrid"]
