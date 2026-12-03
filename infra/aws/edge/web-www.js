// CloudFront Function (cloudfront-js-2.0, viewer request) of the screens' distribution swe-web:
// www.<domain> moves to <domain> (path and query kept); every other request goes on to the screens.
function handler(event) {
  var request = event.request;
  var host = request.headers.host ? request.headers.host.value : '';
  if (host.indexOf('www.') !== 0) {
    return request;
  }
  var query = Object.keys(request.querystring)
    .map(function (key) {
      var item = request.querystring[key];
      return item.value === '' ? key : key + '=' + item.value;
    })
    .join('&');
  return {
    statusCode: 301,
    statusDescription: 'Moved Permanently',
    headers: { location: { value: 'https://' + host.slice(4) + request.uri + (query ? '?' + query : '') } },
  };
}
