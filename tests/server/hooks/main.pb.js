// Sends a message to a topic, for the test of topics.
routerAdd("POST", "/test-publish/{topic}", (e) => {
  const topic = e.request.pathValue("topic");
  $app.realtime().publish(topic, { to: topic });
  return e.noContent(204);
});
