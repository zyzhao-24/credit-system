import assert from "node:assert/strict";
import test from "node:test";
import { openScanCamera } from "../src/lib/scanCamera.ts";

function cameraRig(t, modes, bounds) {
  const requests = [];
  const tracks = [];
  const video = {
    srcObject:null, videoWidth:0, videoHeight:0,
    async play() {
      [this.videoWidth,this.videoHeight] = this.srcObject.getVideoTracks()[0].frame;
    },
  };
  const mediaDevices = {async getUserMedia({video:constraints}) {
    requests.push(constraints);
    assert.ok(tracks.every(track => track.ended), "release previous mode before reopening the lens");
    function fits(n,c) {
      return (!c?.exact || n===c.exact) && (!c?.min || n>=c.min) && (!c?.max || n<=c.max);
    }
    const mode = requests.length === 1 || (!bounds && !constraints.width?.exact) ? modes.at(-1) :
      modes.find(([w,h]) => fits(w,constraints.width) && fits(h,constraints.height));
    if (!mode) throw new DOMException("unavailable native mode","OverconstrainedError");
    const track = {
      frame:mode, ended:false,
      getCapabilities:bounds && (()=>({width:{max:bounds[0]},height:{max:bounds[1]},resizeMode:["none","crop-and-scale"],focusMode:["continuous"]})),
      getSettings:()=>({width:mode[0],height:mode[1],deviceId:"rear"}),
      getConstraints:()=>constraints,
      stop() { this.ended=true; },
    };
    tracks.push(track);
    return {getTracks:()=>[track], getVideoTracks:()=>[track]};
  }};
  const original=Object.getOwnPropertyDescriptor(globalThis,"navigator");
  Object.defineProperty(globalThis,"navigator",{value:{mediaDevices},configurable:true});
  t.after(() => {
    if (original) Object.defineProperty(globalThis,"navigator",original);
    else delete globalThis.navigator;
  });
  return {requests,tracks,video};
}

test("an ignored ideal is followed by an exact acquisition on the same lens",async t => {
  const {video,requests,tracks}=cameraRig(t,[[3840,2160],[1280,720]],[3840,2160]);
  const controller=new AbortController();
  const info=await openScanCamera(video,"",controller.signal);
  assert.deepEqual([info.width,info.height],[3840,2160]);
  assert.equal(requests[1].deviceId.exact,"rear");
  assert.equal(requests[1].width.exact,3840);
  assert.equal(requests[1].height.exact,2160);
  assert.equal(requests[1].resizeMode.exact,"none");
  assert.equal(tracks.at(-1).getConstraints().advanced[0].focusMode,"continuous");
  controller.abort();
  assert.equal(video.srcObject,null);
  assert.ok(tracks.every(track => track.ended));
});

test("absent capabilities and ignored range requests fall back to exact video modes",async t => {
  const {video,requests}=cameraRig(t,[[3840,2160],[1280,720]],undefined);
  const controller=new AbortController();
  const info=await openScanCamera(video,"",controller.signal);
  assert.deepEqual([info.width,info.height],[3840,2160]);
  assert.ok(requests.some(r => r.width?.exact === 3840 && r.height?.exact === 2160));
  controller.abort();
});

test("incompatible axis maxima pick the largest deliverable pixel area",async t => {
  const {video,requests}=cameraRig(t,[[4096,1080],[2560,3072],[3840,2160],[640,480]],[4096,3072]);
  const controller=new AbortController();
  const info=await openScanCamera(video,"rear",controller.signal);
  assert.equal(requests[1].width.exact,4096);
  assert.equal(requests[1].height.exact,3072);
  assert.deepEqual([info.width,info.height],[3840,2160]);
  assert.ok(requests.every(r => r.deviceId.exact==="rear"));
  controller.abort();
});
