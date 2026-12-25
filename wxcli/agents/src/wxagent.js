/*
 * Frida agent for wechat-cli-ios.
 *
 * The agent only uses classes that already exist inside WeChat.  Text and
 * voice sends go through the WeChatTweak manager that is installed on the
 * target device; call helpers build WeChat's own VoIPStartContext.
 *
 * Everything sensitive is wrapped: a failed lookup returns {ok:false} instead
 * of taking the app down.
 */
import ObjC from "frida-objc-bridge";

let audioPlayer = null;

function clsName(o) {
  try {
    return o.$className;
  } catch (e) {
    return "?";
  }
}

function nsString(o, key) {
  try {
    const v = o.valueForKey_(key);
    return v ? v.toString() : null;
  } catch (e) {
    return null;
  }
}

function contexts() {
  const out = [];
  for (const method of [
    "activeUserContext",
    "currentContext",
    "lastContext",
    "rootContext",
  ]) {
    try {
      const fn = ObjC.classes.MMContext[method];
      if (!fn) continue;
      const ctx = fn();
      if (ctx && out.indexOf(ctx) === -1) out.push(ctx);
    } catch (e) {
      /* try the next context */
    }
  }
  return out;
}

function service(name) {
  try {
    const klass = ObjC.classes[name];
    if (!klass) return null;
    for (const ctx of contexts()) {
      try {
        const found = ctx.getService_(klass);
        if (found) return found;
      } catch (e) {
        /* try the next context */
      }
    }
    return null;
  } catch (e) {
    return null;
  }
}

function contactFor(username) {
  try {
    const mgr = service("CContactMgr");
    return mgr ? mgr.getContactByName_(username) : null;
  } catch (e) {
    return null;
  }
}

function chatControllerFor(username) {
  let arr = [];
  try {
    arr = ObjC.chooseSync(ObjC.classes.BaseMsgContentLogicController) || [];
  } catch (e) {
    return null;
  }
  for (let i = 0; i < arr.length; i++) {
    try {
      const contact = arr[i].GetContact();
      if (!contact) continue;
      const user = nsString(contact, "m_nsUsrName");
      if (user === username) return arr[i];
    } catch (e) {
      /* keep looking */
    }
  }
  return null;
}

function findNavigationController() {
  let root = null;
  try {
    const app = ObjC.classes.UIApplication.sharedApplication();
    const wins = app.windows();
    // The first window is often the keyboard (UITextEffectsWindow); the
    // WeChat UI lives in the window whose root is MMMainViewController.
    for (let i = 0; i < wins.count(); i++) {
      const r = wins.objectAtIndex_(i).rootViewController();
      if (r && clsName(r).indexOf("MMMainViewController") !== -1) {
        root = r;
        break;
      }
    }
    if (!root) {
      for (let i = wins.count() - 1; i >= 0; i--) {
        const r = wins.objectAtIndex_(i).rootViewController();
        if (r) {
          root = r;
          break;
        }
      }
    }
  } catch (e) {
    return null;
  }
  if (!root) return null;
  const queue = [root];
  let steps = 0;
  while (queue.length && steps++ < 300) {
    const vc = queue.shift();
    try {
      if (clsName(vc).indexOf("NavigationController") !== -1) return vc;
    } catch (e) {}
    try {
      const nav = vc.navigationController();
      if (nav) return nav;
    } catch (e) {}
    try {
      const children = vc.childViewControllers();
      if (children) {
        for (let i = 0; i < children.count(); i++) queue.push(children.objectAtIndex_(i));
      }
    } catch (e) {}
    try {
      const presented = vc.presentedViewController();
      if (presented) queue.push(presented);
    } catch (e) {}
    try {
      const tab = vc.tabBarController();
      if (tab) queue.push(tab);
    } catch (e) {}
  }
  return null;
}

rpc.exports = {
  ping() {
    return {
      pid: Process.id,
      arch: Process.arch,
      wechat: (() => {
        try {
          return ObjC.classes.WeChatAppUtil ? "objc" : "objc";
        } catch (e) {
          return "objc";
        }
      })(),
      tweak: !!ObjC.classes.WeChatTweakManager,
    };
  },

  sendText(username, text, uiMsgType) {
    // Preferred: WeChat's own Function-Call message sender.  It goes through
    // the real send queue (verified: the bubble does not stay in "sending").
    try {
      const R = ObjC.classes.MessageFunctionCallRegister;
      if (R) {
        const reg = R.alloc().init();
        reg.sendTextMessageToChatId_content_completion_(username, text, null);
        return { ok: true, backend: "function-call" };
      }
    } catch (e) {
      // Fall through to the tweak helper, which only adds a local echo.
    }
    try {
      if (!ObjC.classes.WeChatTweakManager) {
        return { ok: false, error: "MessageFunctionCallRegister and WeChatTweakManager are both missing" };
      }
      ObjC.classes.WeChatTweakManager.sendTextMsg_toUsrName_uiMsgType_(
        text,
        username,
        uiMsgType || 1
      );
      return { ok: true, backend: "tweak-local-echo" };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  },

  sendVoice(username, audPath, duration) {
    try {
      if (!ObjC.classes.WeChatTweakManager) {
        return { ok: false, error: "WeChatTweakManager not present" };
      }
      const ret = ObjC.classes.WeChatTweakManager.sendVoiceWithUser_audPath_mp3Time_(
        username,
        audPath,
        duration
      );
      return { ok: String(ret) === "true", ret: String(ret) };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  },

  contact(username) {
    const contact = contactFor(username);
    if (!contact) return { ok: false, error: "contact not found" };
    return {
      ok: true,
      username: nsString(contact, "m_nsUsrName"),
      nickname: nsString(contact, "m_nsNickName"),
      remark: nsString(contact, "m_nsRemark"),
      klass: clsName(contact),
    };
  },

  canCall(username, video) {
    try {
      const contact = contactFor(username);
      if (!contact) return { ok: false, error: "contact not found" };
      const ui = ObjC.classes.VoipUIManager;
      const can = video
        ? ui.canStartVideoWithContact_(contact)
        : ui.canForceStartVoiceWithContact_(contact);
      return { ok: true, can: !!can, video: !!video };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  },

  /*
   * Experimental: build WeChat's own VoIPStartContext and ask VOIPMgr to
   * start the call.  This has only been verified up to the canStart checks;
   * the CLI requires --yes for the actual call.
   */
  call(username, video, callType) {
    const work = () => {
      try {
        const contact = contactFor(username);
        if (!contact) return { ok: false, error: "contact not found" };
        const ctx = ObjC.classes.VoIPStartContext.alloc().init();
        ctx.setContact_(contact);
        ctx.setIsCaller_(true);
        ctx.setIsAudioMode_(!video);
        ctx.setStartInApp_(true);
        const mgr = service("VOIPMgr");
        if (!mgr) return { ok: false, error: "VOIPMgr service not found" };
        if (video) mgr.VideoCall_withCallType_(ctx, callType || 0);
        else mgr.AudioCall_withCallType_(ctx, callType || 0);
        return { ok: true, scheduled: true };
      } catch (e) {
        return { ok: false, error: String(e) };
      }
    };
    if (typeof ObjC.schedule === "function" && ObjC.mainQueue) {
      ObjC.schedule(ObjC.mainQueue, work);
      return { ok: true, scheduled: true };
    }
    return work();
  },

  /*
   * Experimental: ask WeChat to push a chat page.  Verified to run without
   * crashing, but WeChat may ignore it depending on the current screen.
   */
  pushChat(username) {
    const work = () => {
      try {
        const contact = contactFor(username);
        const mgr = service("MMMsgLogicManager");
        const nav = findNavigationController();
        if (!contact || !mgr || !nav) {
          return { ok: false, error: "missing contact/manager/navigation controller" };
        }
        mgr.PushLogicControllerByContact_navigationController_animated_jumpToLocationNode_(
          contact,
          nav,
          true,
          null
        );
        return { ok: true };
      } catch (e) {
        return { ok: false, error: String(e) };
      }
    };
    if (typeof ObjC.schedule === "function" && ObjC.mainQueue) {
      ObjC.schedule(ObjC.mainQueue, work);
      return { ok: true, scheduled: true };
    }
    return work();
  },

  diag() {
    const out = {};
    try {
      out.loggedIn = !!ObjC.classes.MMContext.isLoggedIn();
      out.contexts = contexts().map((c) => c.$className);
    } catch (e) {
      out.contexts = [];
    }
    for (const name of [
      "CMessageMgr",
      "AudioSender",
      "MMMsgLogicManager",
      "BaseUploadVoiceMgr",
      "UploadVoiceMgr",
      "CContactMgr",
    ]) {
      try {
        out[name] = !!service(name);
      } catch (e) {
        out[name] = false;
      }
    }
    try {
      out.tweak = !!ObjC.classes.WeChatTweakManager;
    } catch (e) {
      out.tweak = false;
    }
    return out;
  },

  playAudio(path) {
    try {
      const err = Memory.alloc(Process.pointerSize);
      const session = ObjC.classes.AVAudioSession.sharedInstance();
      try {
        const category =
          ObjC.classes.NSString.stringWithString_(
            "AVAudioSessionCategoryPlayback"
          );
        session.setCategory_error_(category, err);
        session.setActive_error_(1, err);
      } catch (e) {
        /* keep going; playback may still work */
      }
      const url = ObjC.classes.NSURL.fileURLWithPath_(path);
      const player =
        ObjC.classes.AVAudioPlayer.alloc().initWithContentsOfURL_error_(
          url,
          err
        );
      if (!player) return { ok: false, error: "AVAudioPlayer init failed" };
      player.setVolume_(0.85);
      const playing = player.play();
      audioPlayer = player;
      return {
        ok: !!playing,
        duration: player.duration(),
        playing: !!player.isPlaying(),
      };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  },

  stopAudio() {
    try {
      if (audioPlayer) {
        audioPlayer.stop();
        audioPlayer = null;
      }
      return { ok: true };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  },
};
