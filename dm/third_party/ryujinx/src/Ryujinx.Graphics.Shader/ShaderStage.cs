namespace Ryujinx.Graphics.Shader
{
    public enum ShaderStage : byte
    {
        Compute,
        Vertex,
        TessellationControl,
        TessellationEvaluation,
        Geometry,
        Fragment,

        Count,
    }

    public static class ShaderStageExtensions
    {
        extension(ShaderStage shaderStage)
        {
            /// <summary>
            /// Checks if the shader stage supports render scale.
            /// nxnative: the host's static support_buffer sets render_scale = 1.0f and frag_scale_count = 0
            /// immutably (nvn_mtl.m), so runtime TexelFetchScale / TextureSizeUnscale helpers are always no-ops.
            /// </summary>
            public bool SupportsRenderScale => false;
            
            /// <summary>
            /// Checks if the shader stage is vertex, tessellation or geometry.
            /// </summary>
            public bool IsVtg => 
                shaderStage is ShaderStage.Vertex or
                    ShaderStage.TessellationControl or
                    ShaderStage.TessellationEvaluation or
                    ShaderStage.Geometry;
        }
        
    }
}
