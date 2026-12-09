const NGINX = 5000;
const ORCHESTRATOR = 3002;
const get = (port, path) => new Promise((resolve, reject) => {
  require('http').get({ host: '127.0.0.1', port, path, timeout: 15000 }, (res) => {
    let body = '';
    res.on('data', (d) => { body += d; });
    res.on('end', () => resolve({ status: res.statusCode, body }));
  }).on('timeout', function () {
    this.destroy(new Error('no answer in 15s'));
  }).on('error', reject);
});
(async () => {
  const api = await get(NGINX, '/api/');
  if (api.status !== 200 || !api.body.includes('App is running')) {
    throw new Error('the backend answered ' + api.status + ' on /api/');
  }
  const front = await get(NGINX, '/');
  if (front.status >= 400) {
    throw new Error('the front end answered ' + front.status);
  }
  const health = await get(ORCHESTRATOR, '/health/status');
  if (health.status !== 200 || !health.body.includes('"status":"ok"')) {
    throw new Error('the orchestrator answered ' + health.status + ' on /health/status: it does not reach Temporal');
  }
  console.log('Postiz backend and front end answer on 5000 and its orchestrator reaches Temporal');
})().catch((e) => {
  console.error('Postiz does not answer: ' + e.message);
  process.exit(1);
});
