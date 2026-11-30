# SPDX-License-Identifier: GPL-3.0-or-later
import gpu

def create_outline_shader():

    info = gpu.types.GPUShaderCreateInfo()

    info.vertex_in(0, 'VEC2', "position")

    info.sampler(0, 'FLOAT_2D', "maskTex")

    info.push_constant('FLOAT', "outlineWidth")
    info.push_constant('VEC2', "viewportOrigin")

    info.push_constant('VEC4', "parentColor")
    info.push_constant('VEC4', "childColor")

    info.fragment_out(0, 'VEC4', "fragColor")

    info.vertex_source("""
        void main()
        {
            gl_Position = vec4(
                position, 0.0, 1.0
            );
        }
    """)

    info.fragment_source("""
        vec4 readMask(ivec2 p)
        {
            ivec2 size = textureSize(maskTex, 0);
            if (
                any(lessThan(p, ivec2(0))) ||
                any(greaterThanEqual(p, size))
            )
                return vec4(0.0);
            return texelFetch(maskTex, p, 0);
        }
        void main()
        {
            ivec2 p = ivec2(
                gl_FragCoord.xy - viewportOrigin
            );
            // Do not draw inside occupied geometry.
            if (readMask(p).a > 0.5)
                discard;
            int radius = max(
                1, int(ceil(outlineWidth + 0.5))
            );
            vec4 best = vec4(0.0);
            float bestCoverage = 0.0;
            for (int y = -radius; y <= radius; ++y)
            {
                for (int x = -radius; x <= radius; ++x)
                {
                    if (x == 0 && y == 0)
                        continue;
                    float d = length(
                        vec2(float(x), float(y))
                    );
                    float coverage = clamp(
                        outlineWidth + 0.5 - d,
                        0.0,
                        1.0
                    );
                    if (coverage <= 0.0)
                        continue;
                    vec4 value = readMask(
                        p + ivec2(x, y)
                    );
                    if (value.a < 0.5)
                        continue;
                    if (
                        value.b * coverage >
                        best.b * bestCoverage
                    )
                    {
                        best = value;
                        bestCoverage = coverage;
                    }
                }
            }
            if (best.a < 0.5)
                discard;
            vec4 color = (
                best.r > best.g
                ? parentColor
                : childColor
            );
            fragColor = vec4(
                color.rgb,
                color.a * best.b * bestCoverage
            );
        }
    """)
    return gpu.shader.create_from_info(info)


# ============================================================
# RELATION SHADER
# ============================================================

def create_relation_shader():

    interface = gpu.types.GPUStageInterfaceInfo(
        "quick_family_relation_interface"
    )

    interface.smooth('FLOAT', "vDistance")
    interface.smooth('FLOAT', "vSide")

    interface.flat('VEC4', "vColor")
    interface.flat('FLOAT', "vDashed")

    info = gpu.types.GPUShaderCreateInfo()

    info.vertex_in(0, 'VEC2', "position")
    info.vertex_in(1, 'FLOAT', "arcLength")
    info.vertex_in(2, 'FLOAT', "side")
    info.vertex_in(3, 'VEC4', "color")
    info.vertex_in(4, 'FLOAT', "dashed")

    info.vertex_out(interface)

    info.push_constant('VEC2', "viewportSize")
    info.push_constant('FLOAT', "lineWidth")
    info.push_constant('FLOAT', "dashLength")
    info.push_constant('FLOAT', "dashGap")

    info.fragment_out(0, 'VEC4', "fragColor")

    info.vertex_source("""
        void main()
        {
            vDistance = arcLength;
            vSide = side;
            vColor = color;
            vDashed = dashed;
            vec2 p = position / viewportSize;
            gl_Position = vec4(
                p * 2.0 - 1.0,
                0.0,
                1.0
            );
        }
    """)

    info.fragment_source("""
        void main()
        {
            if (vDashed > 0.5)
            {
                float period = max(
                    dashLength + dashGap,
                    0.001
                );
                if (
                    mod(vDistance, period)
                    > dashLength
                )
                    discard;
            }
            float halfWidth = lineWidth * 0.5;
            float coverage = clamp(
                halfWidth + 0.5 - abs(vSide),
                0.0,
                1.0
            );
            if (coverage <= 0.0)
                discard;
            fragColor = vec4(
                vColor.rgb,
                vColor.a * coverage
            );
        }
    """)
    return gpu.shader.create_from_info(info)


# ============================================================
# VIEWPORT RESOURCES
