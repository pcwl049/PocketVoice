uniform vec2 uRes;
uniform float uTime;
uniform vec3 uCamPos;
uniform vec3 uCamTarget;
uniform float uFocal;
uniform float uGround;
uniform vec4 uBody;
uniform vec4 uRotA;
uniform vec4 uRotB;
uniform vec4 uRotC;
uniform vec4 uPose;
uniform vec4 uSprout;
uniform vec4 uOrbs;
uniform vec3 uColTop;
uniform vec3 uColBottom;
uniform vec3 uColRim;
uniform vec3 uColLeaf;

vec2 rotP(vec2 v, vec2 cs) { return vec2(cs.x * v.x - cs.y * v.y, cs.y * v.x + cs.x * v.y); }
vec2 rotN(vec2 v, vec2 cs) { return vec2(cs.x * v.x + cs.y * v.y, -cs.y * v.x + cs.x * v.y); }

float sdEllipsoid(vec3 p, vec3 r) {
  float k0 = length(p / r);
  float k1 = length(p / (r * r));
  return k0 * (k0 - 1.0) / max(k1, 1e-5);
}

float sdCapsule(vec3 p, vec3 a, vec3 b, float r) {
  vec3 pa = p - a;
  vec3 ba = b - a;
  float h = clamp(dot(pa, ba) / dot(ba, ba), 0.0, 1.0);
  return length(pa - ba * h) - r;
}

float smin(float a, float b, float k) {
  float h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0);
  return mix(b, a, h) - k * h * (1.0 - h);
}

// World -> creature space: undo translation, roll, yaw, pitch, then squash around the feet.
vec3 toLocal(vec3 p) {
  vec3 q = p - vec3(uBody.x, uBody.y, 0.0);
  q.xy = rotN(q.xy, uRotA.xy);
  q.xz = rotP(q.xz, uRotA.zw);
  q.yz = rotN(q.yz, uRotB.xy);
  float sxz = inversesqrt(max(uBody.z, 0.2));
  q.y = (q.y + 0.78) / uBody.z - 0.78;
  q.xz /= sxz;
  return q;
}

float arm(vec3 q, vec2 cs) {
  vec3 r = q - vec3(0.78, -0.14, 0.08);
  r.xy = rotN(r.xy, cs);
  r.x -= 0.17;
  return sdEllipsoid(r, vec3(0.25, 0.135, 0.145) * uPose.w);
}

float sprout(vec3 q) {
  float g = uSprout.x;
  vec3 base = vec3(0.0, 0.68, 0.0);
  vec3 tip = base + vec3(uSprout.y, uSprout.z, 0.0) * 0.38 * g;
  float stem = sdCapsule(q, base, tip, 0.04 * g + 0.004);
  vec3 r = q - tip;
  r.xz = rotP(r.xz, vec2(cos(uPose.z), sin(uPose.z)));
  r.x = abs(r.x);
  r.xy -= uRotB.zw * 0.16 * g;
  r.xy = rotN(r.xy, uRotB.zw);
  float leaf = sdEllipsoid(r, vec3(0.2, 0.038, 0.11) * g + 0.002);
  return min(stem, leaf);
}

vec2 map(vec3 p) {
  vec3 q = toLocal(p);
  float scale = min(uBody.z, inversesqrt(max(uBody.z, 0.2)));
  float body = sdEllipsoid(q, vec3(0.84, 0.76, 0.78));
  float belly = sdEllipsoid(q - vec3(0.0, -0.3, 0.02), vec3(0.9, 0.48, 0.82));
  float d = smin(body, belly, 0.3);
  d = smin(d, arm(q, uRotC.zw), 0.12);
  d = smin(d, arm(vec3(-q.x, q.y, q.z), uRotC.xy), 0.12);
  d += uPose.x * 0.03 * sin(q.x * 6.0 + uTime * 5.1) * sin(q.y * 5.0 + uTime * 4.3) * sin(q.z * 6.0 + uTime * 3.7);
  vec2 res = vec2(d * scale, 1.0);
  if (uSprout.x > 0.02) {
    float s = sprout(q) * scale;
    if (s < res.x) res = vec2(s, 2.0);
  }
  if (uOrbs.x > 0.01) {
    for (int i = 0; i < 3; i++) {
      float fi = float(i);
      float a = uOrbs.y + fi * 2.0944;
      // Orbit at crown height so orbs never pass across the eyes.
      vec3 c = vec3(uBody.x + cos(a) * uOrbs.z, uBody.y + 0.6 + sin(a * 2.0 + fi * 1.7) * 0.08, sin(a) * uOrbs.z * 0.72);
      float od = length(p - c) - (0.07 + 0.018 * fi) * uOrbs.x;
      if (od < res.x) res = vec2(od, 3.0 + fi);
    }
  }
  return res;
}

vec3 calcNormal(vec3 p) {
  vec2 e = vec2(0.0012, -0.0012);
  return normalize(
    e.xyy * map(p + e.xyy).x + e.yyx * map(p + e.yyx).x +
    e.yxy * map(p + e.yxy).x + e.xxx * map(p + e.xxx).x);
}

float calcAO(vec3 p, vec3 n) {
  float occ = 0.0;
  float sca = 1.0;
  for (int i = 0; i < 4; i++) {
    float h = 0.03 + 0.08 * float(i);
    occ += (h - map(p + n * h).x) * sca;
    sca *= 0.75;
  }
  return clamp(1.0 - 1.8 * occ, 0.0, 1.0);
}

vec3 orbColor(float id) {
  if (id < 3.5) return vec3(1.0, 0.66, 0.1);
  if (id < 4.5) return vec3(1.0, 0.28, 0.53);
  return vec3(0.21, 0.65, 1.0);
}

vec3 shade(vec3 p, vec3 rd, float id) {
  vec3 n = calcNormal(p);
  vec3 v = -rd;
  vec3 L = normalize(vec3(-0.5, 0.85, 0.7));
  vec3 H = normalize(L + v);
  float wrap = clamp((dot(n, L) + 0.5) / 1.5, 0.0, 1.0);
  float fill = clamp(dot(n, normalize(vec3(0.8, -0.25, 0.55))), 0.0, 1.0);
  float ndv = clamp(dot(n, v), 0.0, 1.0);
  float fres = pow(1.0 - ndv, 2.4);
  float ndh = clamp(dot(n, H), 0.0, 1.0);
  float spec = pow(ndh, 60.0);
  float gloss = smoothstep(0.982, 0.994, ndh);
  float ao = calcAO(p, n);
  float ground = smoothstep(uGround - 0.02, uGround + 0.45, p.y);

  vec3 base;
  vec3 rim;
  float glossAmt = 0.6;
  if (id < 1.5) {
    vec3 q = toLocal(p);
    base = mix(uColBottom, uColTop, smoothstep(-0.75, 0.7, q.y));
    rim = uColRim;
  } else if (id < 2.5) {
    base = uColLeaf;
    rim = vec3(0.8, 1.0, 0.45);
    glossAmt = 0.35;
  } else {
    base = orbColor(id);
    rim = vec3(1.0);
  }

  vec3 col = base * (0.3 + 0.8 * wrap);
  col += base * fill * vec3(0.22, 0.16, 0.2);
  col += base * (0.5 + 0.5 * n.y) * 0.1;
  col *= mix(0.62, 1.0, ao) * mix(0.72, 1.0, ground);
  col = mix(col, rim, fres * 0.55);
  col += (spec * 0.5 + gloss * glossAmt) * vec3(1.0, 0.98, 0.95);
  col += uPose.y * base * 0.5 * (0.4 + ndv);
  return col;
}

void main() {
  vec2 uv = (gl_FragCoord.xy - 0.5 * uRes) / uRes.y;
  vec3 ro = uCamPos;
  vec3 fw = normalize(uCamTarget - ro);
  vec3 rt = normalize(cross(fw, vec3(0.0, 1.0, 0.0)));
  vec3 up = cross(rt, fw);
  vec3 rd = normalize(fw * uFocal + uv.x * rt + uv.y * up);
  float pix = 1.0 / (uRes.y * uFocal);

  float shadow = 0.0;
  if (rd.y < 0.0) {
    vec3 g = ro + rd * ((uGround - ro.y) / rd.y);
    vec2 dxz = (g.xz - vec2(uBody.x, 0.05)) / vec2(1.0, 0.7);
    float lift = clamp(uBody.y / 0.7, 0.0, 1.0);
    shadow = (1.0 - smoothstep(0.15, mix(0.95, 0.6, lift), length(dxz))) * mix(0.3, 0.1, lift);
  }

  float cover = 0.0;
  vec3 rgb = vec3(0.0);
  vec3 oc = ro - vec3(uBody.x, uBody.y + 0.25, 0.0);
  float b = dot(oc, rd);
  float h = b * b - (dot(oc, oc) - 3.4);
  if (h > 0.0) {
    h = sqrt(h);
    float t = max(-b - h, 0.01);
    float tEnd = -b + h;
    float best = 1e4;
    float tBest = t;
    float idBest = 1.0;
    float idHit = 1.0;
    bool hit = false;
    for (int i = 0; i < 96; i++) {
      vec2 m = map(ro + rd * t);
      float ratio = m.x / t;
      if (ratio < best) { best = ratio; tBest = t; idBest = m.y; }
      if (m.x < 0.0006 * t) { hit = true; idHit = m.y; break; }
      t += m.x * 0.9;
      if (t > tEnd) break;
    }
    if (hit) {
      cover = 1.0;
      rgb = shade(ro + rd * t, rd, idHit);
    } else {
      cover = 1.0 - smoothstep(0.0, 1.6 * pix, best);
      if (cover > 0.0) rgb = shade(ro + rd * tBest, rd, idBest);
    }
  }

  rgb = pow(clamp(rgb, 0.0, 1.0), vec3(0.4545));
  gl_FragColor = vec4(rgb * cover, cover) + vec4(vec3(0.18, 0.08, 0.22) * shadow, shadow) * (1.0 - cover);
}
