import * as THREE from './three.module.js';

async function render() {
    const {width, height, fps, style, phase, bpm} = await (await fetch('./settings')).json();
    const engine = new THREE.WebGLRenderer({antialias: false, alpha: false});
    engine.debug.onShaderError = () => { throw new Error('Video shader compilation failed'); };
    const target = new THREE.WebGLRenderTarget(width, height, {depthBuffer: false});
    const buffer = new Uint8Array(width * height * 4);
    const source = new THREE.DataTexture(buffer, width, height);
    source.colorSpace = THREE.SRGBColorSpace;
    const scene = new THREE.Scene();
    const camera = new THREE.Camera();
    const uniforms = {
        frame: {value: source}, time: {value: 0}, phase: {value: phase},
        style: {value: style}, bpm: {value: bpm}, pixel: {value: new THREE.Vector2(1/width, 1/height)}
    };
    const shader = new THREE.ShaderMaterial({
        uniforms, depthTest: false, depthWrite: false,
        vertexShader: `
            varying vec2 coord;
            void main() { coord = uv; gl_Position = vec4(position.xy, 0., 1.); }
        `,
        fragmentShader: `
            varying vec2 coord;
            uniform sampler2D frame;
            uniform float time, phase, bpm;
            uniform int style;
            uniform vec2 pixel;
            void main() {
                vec3 original = texture2D(frame, coord).rgb;
                float luma = dot(original, vec3(.2126, .7152, .0722));
                // Lift shadow luminance with a color-preserving gain; a small
                // neutral shoulder reveals near-black detail without greying the edges.
                float gain = 1. + .65 * (1. - smoothstep(.03, .65, luma));
                vec3 graded = original * gain + (1. - original) * (1. - original) *
                    (.19 * sqrt(luma) + .10 * luma);
                float pulse = .68 + .32 * cos(time * bpm / 60. * 6.283185);
                vec3 blur = (texture2D(frame, coord + vec2(3.*pixel.x,0.)).rgb +
                            texture2D(frame, coord - vec2(3.*pixel.x,0.)).rgb +
                            texture2D(frame, coord + vec2(0.,3.*pixel.y)).rgb +
                            texture2D(frame, coord - vec2(0.,3.*pixel.y)).rgb) * .25;
                float edge = length(original - blur);
                vec2 p = (coord - .5) * vec2(pixel.y/pixel.x,1.);
                float field;
                vec3 accent;
                if (style == 0) {
                    field = pow(.5+.5*sin(length(p)*39.-time*1.8+phase), 7.);
                    accent = vec3(.86,.20,.44);
                } else if (style == 1) {
                    field = pow(.5+.5*sin(p.x*17.+p.y*11.+time*.85+phase), 6.);
                    accent = vec3(.21,.67,.94);
                } else {
                    float angle = atan(p.y, p.x + .00001);
                    field = pow(.5+.5*cos(angle*5.+length(p)*21.-time*.9+phase), 7.);
                    accent = vec3(.95,.53,.17);
                }
                graded += accent * (.13*field*pulse*sqrt(luma) + .13*edge);
                // Render target is untagged; store display-encoded sRGB exactly once.
                gl_FragColor = sRGBTransferOETF(vec4(clamp(graded,0.,1.),1.));
            }
        `,
    });
    const geometry = new THREE.PlaneGeometry(2, 2);
    scene.add(new THREE.Mesh(geometry, shader));
    try {
        for (let index = 0; ; index++) {
            const incoming = await fetch('./frame', {cache: 'no-store'});
            if (incoming.status === 204) break;
            if (!incoming.ok) throw new Error('Source frame read failed');
            const bytes = new Uint8Array(await incoming.arrayBuffer());
            if (bytes.length !== buffer.length) throw new Error('Truncated source frame');
            buffer.set(bytes);
            source.needsUpdate = true;
            uniforms.time.value = index / fps;
            engine.setRenderTarget(target);
            engine.render(scene, camera);
            if (engine.getContext().isContextLost()) throw new Error('WebGL context lost');
            await engine.readRenderTargetPixelsAsync(target, 0, 0, width, height, buffer);
            const outgoing = await fetch('./frame', {method: 'POST', body: buffer});
            if (!outgoing.ok) throw new Error('Rendered frame write failed');
        }
        await fetch('./done', {method: 'POST'});
    } finally {
        geometry.dispose(); shader.dispose(); source.dispose(); target.dispose(); engine.dispose();
    }
}
render().catch(error => fetch('./error', {method: 'POST', body: String(error).slice(0, 500)}));
