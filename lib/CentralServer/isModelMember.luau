--!strict
-- Whether something inside a tagged Model is one of its hitboxes: its Parts and MeshParts, except
-- an accessory's or a tool's (things worn or held, not the body that is hit) and any with CanQuery
-- off, which no other query finds either. Asked once, when the part is met: turning CanQuery on or
-- off later changes nothing.
local function isModelMember(instance: Instance): boolean
	return (instance:IsA("Part") or instance:IsA("MeshPart"))
		and instance.CanQuery
		and instance:FindFirstAncestorWhichIsA("Accoutrement") == nil
		and instance:FindFirstAncestorWhichIsA("Tool") == nil
end

return isModelMember
