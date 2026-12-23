using System;

namespace AndroidTestHelper.Update
{
    /// <summary>Ошибка обновления с текстом, который можно показать пользователю.</summary>
    internal class UpdateException : Exception
    {
        public UpdateException(string message)
            : base(message)
        {
        }

        public UpdateException(string message, Exception innerException)
            : base(message, innerException)
        {
        }
    }
}
