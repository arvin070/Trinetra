// Synthetic demo only. No external identities, OSINT requests or inferred allegations.
let currentTelemetry = { nodes: 0, alerts: 0, risk: 'UNAVAILABLE', data_mode: 'DISABLED' };

module.exports = {
    init: (io, { demoMode = process.env.DFAP_DEMO_MODE === 'true', schedule = setInterval } = {}) => {
        if (!demoMode) return [];
        currentTelemetry = { nodes: 4, alerts: 0, risk: 'SYNTHETIC_DEMO', data_mode: 'SYNTHETIC_DEMO' };
        return [schedule(() => io.emit('telemetry_update', { ...currentTelemetry }), 5000)];
    },
    getCurrentTelemetry: () => ({ ...currentTelemetry })
};
