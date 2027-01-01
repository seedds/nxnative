namespace Ryujinx.Graphics.Shader
{
    public readonly struct TextureDescriptor
    {
        // New fields should be added to the end of the struct to keep disk shader cache compatibility.

        public readonly int Set;
        public readonly int Binding;

        public readonly SamplerType Type;
        public readonly TextureFormat Format;

        public readonly int CbufSlot;
        public readonly int HandleIndex;
        public readonly int ArrayLength;

        public readonly bool Separate;

        public readonly TextureUsageFlags Flags;

        // nxnative: a buffer image's index in the offset table (TranslationFlags.MetalBufferImageBias), -1 for any other
        public readonly int BufferBias;

        // nxnative: true when every access through this non-pooled fallback array is proven to read only c[2] table slots < 32
        public readonly bool C2SlotArray;

        // nxnative: true when at least one non-query instruction (sample/fetch/image op) gave this binding an accurate type
        public readonly bool AccurateType;

        public TextureDescriptor(
            int set,
            int binding,
            SamplerType type,
            TextureFormat format,
            int cbufSlot,
            int handleIndex,
            int arrayLength,
            bool separate,
            TextureUsageFlags flags,
            int bufferBias = -1,
            bool c2SlotArray = false,
            bool accurateType = false)
        {
            Set = set;
            Binding = binding;
            Type = type;
            Format = format;
            CbufSlot = cbufSlot;
            HandleIndex = handleIndex;
            ArrayLength = arrayLength;
            Separate = separate;
            Flags = flags;
            BufferBias = bufferBias;
            C2SlotArray = c2SlotArray;
            AccurateType = accurateType;
        }
    }
}
