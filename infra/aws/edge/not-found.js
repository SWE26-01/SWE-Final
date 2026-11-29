// CloudFront Function (cloudfront-js-2.0, viewer request) of the default behaviour: there is no
// website on this domain (the screens are on Vercel and call /hub, /studio, /collector, /gateway
// server to server), so every other path is answered 404 at the edge.
function handler(event) {
  return { statusCode: 404, statusDescription: 'Not Found' };
}
