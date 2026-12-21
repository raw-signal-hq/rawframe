//!HOOK MAIN
//!BIND HOOKED
//!DESC RawFrame Dark-Gaming TikTok Pro Shader (Anti-Crush Blacks + Local Clarity + OLED Punch)

#define BLACK_FLOOR       0.018  // Lifts pure 0.0 blacks slightly so TikTok H.264 won't block-crush dark scenes
#define CLARITY_STRENGTH  0.26   // Crisp local contrast to counter post-upload softening (halo-free)
#define CONTRAST_CURVE    0.12   // Subtle OLED S-curve depth
#define SAT_BOOST         1.10   // Clean mobile OLED color pop
#define ACCENT_RED_BOOST  0.14   // Crisp red UI/warning/indicator pop
#define COOL_SHADOWS      0.035  // Subtle cool steel shadow separation

float luma(vec3 c) {
    return dot(c, vec3(0.2126, 0.7152, 0.0722));
}

vec4 hook() {
    vec4 px = HOOKED_texOff(0);
    vec3 col = px.rgb;

    // 1. 9-tap local contrast (clarity) weighted toward midtones
    vec3 blur = (
        HOOKED_texOff(vec2(-2.0, -2.0)).rgb +
        HOOKED_texOff(vec2( 0.0, -2.0)).rgb +
        HOOKED_texOff(vec2( 2.0, -2.0)).rgb +
        HOOKED_texOff(vec2(-2.0,  0.0)).rgb +
        col +
        HOOKED_texOff(vec2( 2.0,  0.0)).rgb +
        HOOKED_texOff(vec2(-2.0,  2.0)).rgb +
        HOOKED_texOff(vec2( 0.0,  2.0)).rgb +
        HOOKED_texOff(vec2( 2.0,  2.0)).rgb
    ) / 9.0;

    float y = luma(col);
    float mid_mask = 1.0 - pow(abs(y * 2.0 - 1.0), 2.0);
    col = clamp(col + (col - blur) * CLARITY_STRENGTH * (0.45 + 0.55 * mid_mask), 0.0, 1.0);

    // 2. Subtle S-curve contrast for mobile OLED punch
    vec3 scurve = col * col * (3.0 - 2.0 * col);
    col = mix(col, scurve, CONTRAST_CURVE);

    // 3. Clean saturation boost around luma
    float y2 = luma(col);
    col = clamp(mix(vec3(y2), col, SAT_BOOST), 0.0, 1.0);

    // 4. Cool shadow separation + gentle red accent pop
    float shadow_w = pow(1.0 - clamp(y2, 0.0, 1.0), 2.0);
    col.b = clamp(col.b + COOL_SHADOWS * shadow_w * y2 * 2.0, 0.0, 1.0);
    col.r = clamp(col.r - COOL_SHADOWS * 0.35 * shadow_w * y2 * 2.0, 0.0, 1.0);
    float red_dom = max(0.0, col.r - max(col.g, col.b));
    col.r = clamp(col.r + red_dom * ACCENT_RED_BOOST, 0.0, 1.0);

    // 5. Anti-crush black floor lift
    col = col * (1.0 - BLACK_FLOOR) + vec3(BLACK_FLOOR);

    return vec4(clamp(col, 0.0, 1.0), px.a);
}
