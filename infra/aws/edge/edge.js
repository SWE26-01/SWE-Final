// CloudFront Function swe-edge (cloudfront-js-2.0, viewer request) on the backend's API behaviours.
// Only this passes; everything else is answered 404 here, before it reaches AWS:
//   /hub/*, /studio/*, /collector/*   prefix dropped (the origin's X-Swe-App header tells the ALB which
//                                     service), x-swe-edge: 1 added: the services then allow only their
//                                     public paths (services/common/edge.py). A viewer's own value is replaced.
//   GET /gateway/devices              -> GET /devices of the home's Device Gateway (it checks the dashboard
//                                     token); no other Gateway path or method
//   /agents/<id>/...                  the runtime's public surface only: GET .well-known/agent-card.json and
//                                     POST a2a/v1 of an agent made in Studio (prefix kept)
var API = /^\/(hub|studio|collector)(\/.*)?$/;
var AGENT = /^\/agents\/[a-z0-9][a-z0-9_-]{0,63}\/(\.well-known\/agent-card\.json|a2a\/v1)$/;

function notFound() {
  return { statusCode: 404, statusDescription: 'Not Found' };
}

function handler(event) {
  var request = event.request;
  var uri = request.uri;
  var api = uri.match(API);
  if (api) {
    request.uri = api[2] || '/';
    request.headers['x-swe-edge'] = { value: '1' };
    return request;
  }
  if (uri === '/gateway/devices') {
    if (request.method !== 'GET') {
      return notFound();
    }
    request.uri = '/devices';
    request.headers['x-swe-edge'] = { value: '1' };
    return request;
  }
  var agent = uri.match(AGENT);
  if (agent && request.method === (agent[1] === 'a2a/v1' ? 'POST' : 'GET')) {
    return request;
  }
  return notFound();
}
