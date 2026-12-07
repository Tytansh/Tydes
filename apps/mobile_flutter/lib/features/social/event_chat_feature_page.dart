// Native chat opens synchronously; web fetches the room UI only when needed.
export 'event_chat_page.dart'
    if (dart.library.js_interop) 'event_chat_feature_page_web.dart'
    show EventChatPage;
