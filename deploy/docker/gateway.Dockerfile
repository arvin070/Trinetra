# TRINETRA Command Centre and API gateway (program Module 17): Node standard library only, no npm packages.
FROM node:20-alpine
LABEL org.opencontainers.image.title="TRINETRA Command Centre gateway"
WORKDIR /app
COPY ["frontend/chandiger hackathon/dfap-prototype/gateway.js", "frontend/chandiger hackathon/dfap-prototype/command-centre.js", "./"]
COPY ["frontend/chandiger hackathon/dfap-prototype/frontend/command-centre", "./frontend/command-centre"]
ENV NODE_ENV=production PORT=3000 TRINETRA_LEGACY_UI=off TRINETRA_GATEWAY_HOST=0.0.0.0
USER node
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=4 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:3000/"]
CMD ["node", "command-centre.js"]
